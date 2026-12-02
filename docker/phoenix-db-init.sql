-- The Postgres role Phoenix connects as (compose profile `tracing`, docs/observability.md).
--
-- Run by the one-shot `phoenix-db-init` service before every Phoenix start, with psql as Beacon's
-- database superuser. It refuses to run without the tracing secrets, then makes sure that:
--   * the role `phoenix` exists, can log in with PHOENIX_DB_PASSWORD and has no special powers;
--   * the schema `phoenix` and everything in it belongs to that role (an install that ran
--     Phoenix as the superuser before has its tables there, owned by the superuser);
--   * nothing else in the database is open to it: Beacon's tables in `public` are not.
-- Running it again changes nothing, except a new PHOENIX_DB_PASSWORD (that is how it rotates).
--
-- The secrets come from the environment through \getenv (psql 15+), so they never appear on a
-- command line, and :'name' quotes them as SQL literals.

\set ON_ERROR_STOP on

\getenv db_password PHOENIX_DB_PASSWORD
\getenv admin_password PHOENIX_ADMIN_PASSWORD
\getenv phoenix_secret PHOENIX_SECRET
-- \getenv leaves a variable undefined when the environment lacks it; treat that as empty.
\if :{?db_password}
\else
  \set db_password ''
\endif
\if :{?admin_password}
\else
  \set admin_password ''
\endif
\if :{?phoenix_secret}
\else
  \set phoenix_secret ''
\endif

-- The preflight. An empty admin password must never reach Phoenix: it would fall back to its
-- factory password "admin", and whoever reaches a Phoenix with that one can reset the admin
-- account. The database password goes into a URL, so it is kept to URL-safe characters.
SELECT CASE
    WHEN :'phoenix_secret' = '' THEN
        'PHOENIX_SECRET is empty: set it in .env (docker/phoenix-keys.sh --init-secrets)'
    WHEN :'db_password' = '' THEN
        'PHOENIX_DB_PASSWORD is empty: set it in .env (docker/phoenix-keys.sh --init-secrets)'
    WHEN :'db_password' !~ '^[A-Za-z0-9._~-]+$' THEN
        'PHOENIX_DB_PASSWORD may only hold letters, digits and . _ ~ - (use openssl rand -hex 32)'
    WHEN :'admin_password' = '' THEN
        'PHOENIX_ADMIN_PASSWORD is empty: set it in .env (docker/phoenix-keys.sh --init-secrets)'
    WHEN :'admin_password' = 'admin' THEN
        'PHOENIX_ADMIN_PASSWORD must not be Phoenix''s default password'
    WHEN :'admin_password' = :'phoenix_secret' THEN
        'PHOENIX_ADMIN_PASSWORD must differ from PHOENIX_SECRET'
    WHEN :'admin_password' = :'db_password' THEN
        'PHOENIX_ADMIN_PASSWORD must differ from PHOENIX_DB_PASSWORD'
END AS refusal \gset
\if :{?refusal}
  -- psql cannot exit with an error by itself: raise one, which ON_ERROR_STOP turns into exit 3.
  SELECT format('DO $refuse$ BEGIN RAISE EXCEPTION USING MESSAGE = %L; END $refuse$', :'refusal') \gexec
\endif

-- One transaction: a run that fails halfway leaves the database as it was.
BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'phoenix') THEN
        CREATE ROLE phoenix;
    END IF;
END
$$;

-- Every run, so a role of this name that existed before ends up like a new one.
ALTER ROLE phoenix WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    PASSWORD :'db_password';

-- Phoenix finds its schema through the role's search_path, not through its
-- PHOENIX_SQL_DATABASE_SCHEMA setting: with that setting Phoenix runs CREATE SCHEMA IF NOT
-- EXISTS on every start, which needs CREATE on the whole database, and a role that may create
-- schemas could create one that comes before `public` in the search_path of Beacon's own role.
ALTER ROLE phoenix SET search_path = phoenix;
-- A setting for this role in this database alone (ALTER ROLE ... IN DATABASE) would win over the
-- one above, so there must be none. :"DBNAME" is psql's name of the current database, quoted.
ALTER ROLE phoenix IN DATABASE :"DBNAME" RESET ALL;

CREATE SCHEMA IF NOT EXISTS phoenix AUTHORIZATION phoenix;
ALTER SCHEMA phoenix OWNER TO phoenix;

-- A role of this name may have been given memberships or grants before (pg_read_all_data, say).
-- Take them all back: the only way in is the schema above. Only grants that exist are revoked,
-- so the privileges of everything else stay exactly as they were. Whatever this cannot take
-- back stops the run (the check at the end).
DO $$
DECLARE
    item record;
BEGIN
    FOR item IN
        SELECT roleid::regrole AS granted, grantor::regrole AS grantor
        FROM pg_auth_members
        WHERE member = 'phoenix'::regrole
    LOOP
        EXECUTE format('REVOKE %s FROM phoenix GRANTED BY %s', item.granted, item.grantor);
    END LOOP;

    IF EXISTS (
        SELECT FROM pg_database AS d, aclexplode(d.datacl) AS acl
        WHERE d.datname = current_database() AND acl.grantee = 'phoenix'::regrole
    ) THEN
        EXECUTE format('REVOKE ALL ON DATABASE %I FROM phoenix', current_database());
    END IF;

    FOR item IN
        SELECT DISTINCT n.nspname AS name
        FROM pg_namespace AS n, aclexplode(n.nspacl) AS acl
        WHERE acl.grantee = 'phoenix'::regrole AND n.nspname <> 'phoenix'
    LOOP
        EXECUTE format('REVOKE ALL ON SCHEMA %I FROM phoenix', item.name);
    END LOOP;

    -- Tables, views and sequences; ALL TABLES-style grants show up here one by one. A grant on
    -- some columns only (GRANT SELECT (col) ON ...) goes with the REVOKE on its table.
    FOR item IN
        SELECT c.oid::regclass AS name, c.relkind = 'S' AS is_sequence
        FROM pg_class AS c
        WHERE c.relnamespace <> 'phoenix'::regnamespace
          AND (
              EXISTS (
                  SELECT FROM aclexplode(c.relacl) AS acl WHERE acl.grantee = 'phoenix'::regrole
              )
              OR EXISTS (
                  SELECT FROM pg_attribute AS a, aclexplode(a.attacl) AS acl
                  WHERE a.attrelid = c.oid AND acl.grantee = 'phoenix'::regrole
              )
          )
    LOOP
        EXECUTE format(
            'REVOKE ALL ON %s %s FROM phoenix',
            CASE WHEN item.is_sequence THEN 'SEQUENCE' ELSE 'TABLE' END,
            item.name
        );
    END LOOP;

    FOR item IN
        SELECT DISTINCT p.oid::regprocedure AS name
        FROM pg_proc AS p, aclexplode(p.proacl) AS acl
        WHERE acl.grantee = 'phoenix'::regrole AND p.pronamespace <> 'phoenix'::regnamespace
    LOOP
        EXECUTE format('REVOKE ALL ON ROUTINE %s FROM phoenix', item.name);
    END LOOP;

    -- Default privileges: what tables another role creates LATER (Beacon's next migration)
    -- would grant to this one. Those the role sets for its own objects are its business.
    FOR item IN
        SELECT DISTINCT
            d.defaclrole::regrole AS owner,
            CASE WHEN d.defaclnamespace = 0 THEN ''
                 ELSE format('IN SCHEMA %I', d.defaclnamespace::regnamespace) END AS scope,
            CASE d.defaclobjtype
                WHEN 'r' THEN 'TABLES'
                WHEN 'S' THEN 'SEQUENCES'
                WHEN 'f' THEN 'ROUTINES'
                WHEN 'T' THEN 'TYPES'
                WHEN 'n' THEN 'SCHEMAS'
            END AS kind
        FROM pg_default_acl AS d, aclexplode(d.defaclacl) AS acl
        WHERE acl.grantee = 'phoenix'::regrole AND d.defaclrole <> 'phoenix'::regrole
    LOOP
        EXECUTE format(
            'ALTER DEFAULT PRIVILEGES FOR ROLE %s %s REVOKE ALL ON %s FROM phoenix',
            item.owner, item.scope, item.kind
        );
    END LOOP;

    -- Server settings a superuser let it change (GRANT SET / ALTER SYSTEM ON PARAMETER): some
    -- of them run programs on the server.
    FOR item IN
        SELECT DISTINCT p.parname AS name
        FROM pg_parameter_acl AS p, aclexplode(p.paracl) AS acl
        WHERE acl.grantee = 'phoenix'::regrole
    LOOP
        EXECUTE format('REVOKE ALL ON PARAMETER %s FROM phoenix', item.name);
    END LOOP;
END
$$;

-- What every role gets: databases created by PostgreSQL 14 or older let anyone create tables in
-- `public`. Beacon connects as the superuser, which does not need it.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- Hand over what an earlier Phoenix, connected as the superuser, created in the schema.
-- Indexes, row types and sequences that belong to a column (serial, identity) follow their table
-- and cannot be given away on their own.
DO $$
DECLARE
    item record;
BEGIN
    FOR item IN
        SELECT
            c.oid::regclass AS name,
            CASE c.relkind
                WHEN 'v' THEN 'VIEW'
                WHEN 'm' THEN 'MATERIALIZED VIEW'
                WHEN 'S' THEN 'SEQUENCE'
                WHEN 'f' THEN 'FOREIGN TABLE'
                ELSE 'TABLE'
            END AS kind
        FROM pg_class AS c
        WHERE c.relnamespace = 'phoenix'::regnamespace
          AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
          AND c.relowner <> 'phoenix'::regrole
          AND NOT EXISTS (
              SELECT FROM pg_depend AS d
              WHERE d.classid = 'pg_class'::regclass
                AND d.objid = c.oid
                AND d.deptype IN ('a', 'i')
          )
    LOOP
        EXECUTE format('ALTER %s %s OWNER TO phoenix', item.kind, item.name);
    END LOOP;

    -- Enums, domains, ranges and standalone composite types.
    FOR item IN
        SELECT t.oid::regtype AS name, CASE t.typtype WHEN 'd' THEN 'DOMAIN' ELSE 'TYPE' END AS kind
        FROM pg_type AS t
        LEFT JOIN pg_class AS c ON c.oid = t.typrelid
        WHERE t.typnamespace = 'phoenix'::regnamespace
          AND t.typowner <> 'phoenix'::regrole
          AND t.typtype IN ('c', 'd', 'e', 'r')
          AND (t.typtype <> 'c' OR c.relkind = 'c')
    LOOP
        EXECUTE format('ALTER %s %s OWNER TO phoenix', item.kind, item.name);
    END LOOP;

    -- Functions, procedures and aggregates.
    FOR item IN
        SELECT p.oid::regprocedure AS name
        FROM pg_proc AS p
        WHERE p.pronamespace = 'phoenix'::regnamespace
          AND p.proowner <> 'phoenix'::regrole
    LOOP
        EXECUTE format('ALTER ROUTINE %s OWNER TO phoenix', item.name);
    END LOOP;
END
$$;

-- Refuse to go on if the role still reaches anything outside its schema. pg_shdepend lists every
-- object a role owns or holds a grant on (it is what stops DROP ROLE). What can still be there:
-- a grant made by another role than the object's owner (only that role can take it back), a kind
-- of grant the block above does not revoke, or an object the role owns elsewhere (a schema named
-- like Beacon's role, say, would come first in Beacon's search_path).
DO $$
DECLARE
    leftover text;
BEGIN
    SELECT string_agg(DISTINCT format('%s %s', o.type, o.identity), ', ')
    INTO leftover
    FROM (
        -- Only this database and objects shared by all of them, except the other databases
        -- and tablespaces (a grant there gives nothing in this one). OFFSET 0 keeps this a
        -- subquery of its own, filtered first: pg_identify_object only knows this database.
        SELECT * FROM pg_shdepend AS d
        WHERE d.refclassid = 'pg_authid'::regclass
          AND d.refobjid = 'phoenix'::regrole
          AND (
              d.dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
              OR (d.dbid = 0 AND d.classid = 'pg_parameter_acl'::regclass)
          )
          -- Its own large objects and the default privileges of its own future objects.
          AND NOT (
              d.deptype = 'o'
              AND d.classid IN ('pg_largeobject'::regclass, 'pg_default_acl'::regclass)
          )
        OFFSET 0
    ) AS d,
    pg_identify_object(d.classid, d.objid, d.objsubid) AS o
    WHERE o.schema IS DISTINCT FROM 'phoenix'
      AND NOT (o.type = 'schema' AND o.identity = 'phoenix')
      -- Its own sessions' temporary tables.
      AND coalesce(o.schema, '') !~ '^pg_(toast_)?temp_';

    IF leftover IS NOT NULL THEN
        RAISE EXCEPTION USING MESSAGE = format(
            'the role phoenix still reaches %s; revoke that (as the role that granted it) or '
            'move it to another owner, then run this again', leftover);
    END IF;
END
$$;

COMMIT;

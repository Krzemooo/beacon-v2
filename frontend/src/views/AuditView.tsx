import { NavLink, Outlet } from "react-router";

/**
 * Audit: two tabs, each its own route so a link opens the right one. The
 * sidebar's Audit item and the breadcrumb match on the `/audit` prefix, so
 * they stay active on both.
 */
export function AuditView() {
  return (
    <section className="page">
      <nav className="page-tabs" aria-label="Audit sections">
        {/* `end`: "/audit" must not stay current on "/audit/llm". NavLink sets aria-current itself. */}
        <NavLink to="/audit" end className="tab">
          Audit log
        </NavLink>
        <NavLink to="/audit/llm" className="tab">
          LLM calls
        </NavLink>
      </nav>
      <Outlet />
    </section>
  );
}

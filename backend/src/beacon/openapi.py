"""Print the API's OpenAPI schema as JSON.

    uv run python -m beacon.openapi > ../frontend/src/api/openapi.json

The panel's TypeScript types are generated from that file
(``npm run api:types``), so a backend model change shows up as a type error
in the panel instead of a runtime surprise. CI fails if either generated
file is out of date.
"""

import json

from beacon.config import Settings
from beacon.main import create_app


def main() -> None:
    # Building the app does not touch the database; only startup would.
    schema = create_app(Settings()).openapi()
    print(json.dumps(schema, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

"""Business logic. REST routes, MCP tools and Genie all call these; every query filters on the
caller's user_id, so isolation does not depend on which door a request came through."""

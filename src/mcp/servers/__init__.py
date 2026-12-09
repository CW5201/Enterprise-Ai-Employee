"""Built-in reference MCP servers (Phase 2.2).

Each module is a standalone FastMCP stdio server so it can be registered in
``config/settings.yaml`` exactly like a third-party MCP server::

    servers:
      - name: filesystem
        transport: stdio
        command: python
        args: ["-m", "src.mcp.servers.filesystem"]
      - name: database
        transport: stdio
        command: python
        args: ["-m", "src.mcp.servers.database"]
      - name: tasks
        transport: stdio
        command: python
        args: ["-m", "src.mcp.servers.tasks"]     # needs EAE_MCP_TASKS_API
      - name: email
        transport: stdio
        command: python
        args: ["-m", "src.mcp.servers.email"]     # needs EAE_MCP_EMAIL_*
      - name: calendar
        transport: stdio
        command: python
        args: ["-m", "src.mcp.servers.calendar"]  # needs EAE_MCP_CALENDAR_URL

The optional adapters (tasks / email / calendar) report ``unavailable`` until
their environment variables are set; email and calendar sending tools are
``high`` risk via ``tool_overrides``.

Both are disabled until the deployment adds them; the tool center itself is
still off by default.
"""

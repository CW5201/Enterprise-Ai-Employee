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

Both are disabled until the deployment adds them; the tool center itself is
still off by default.
"""

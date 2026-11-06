from mcp.server.mcpserver import MCPServer
from business_tools import register_business_tools

mcp = MCPServer('x-crm-ai calendars and deals')
register_business_tools(mcp)

if __name__ == '__main__':
    mcp.run()

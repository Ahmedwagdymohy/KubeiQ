# KubeiQ in the MCP Registry

`server.json` describes KubeiQ's MCP server for the official MCP Registry
(`registry.modelcontextprotocol.io`). It is not published yet.

KubeiQ is self-hosted, so the entry has no fixed address: it is a remote server (streamable HTTP)
at `https://<your-kubeiq>/api/v1/mcp`, with the host as a variable. A tool signs in through OAuth
(the endpoint publishes its metadata, see `docs/user/mcp.md`) or sends a personal API token as
`Authorization: Bearer <api-token>`. The entry therefore names no header and no secret.

## Before Publishing

1. Set `version` to the release being published. Keep it equal to the KubeiQ version.
2. Check the file against the schema the registry uses today. The `$schema` address and the form
   of a remote with variables have changed between registry versions:

   ```bash
   mcp-publisher validate integrations/mcp-registry/server.json
   ```

3. The name `io.github.ahmedwagdymohy/kubeiq` is proven by signing in to GitHub as the owner of
   the repository. A name under an own domain (`dev.kubeiq/...`) needs a DNS record instead.

## Publishing

```bash
mcp-publisher login github
mcp-publisher publish integrations/mcp-registry/server.json
```

Publishing is public and a version cannot be changed afterwards: a correction is a new version.

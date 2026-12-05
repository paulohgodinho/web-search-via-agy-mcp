# web-search-via-agy-mcp

## Installation

Requirements:

- [Antigravity CLI](https://antigravity.google/docs/cli/reference) (`agy`), installed and signed in
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- Git

Install globally (all your projects):

```bash
claude mcp add --scope user web-search-via-agy -- uvx --from git+https://github.com/paulohgodinho/web-search-via-agy-mcp web-search-via-agy-mcp
```

Or install locally (current project only):

```bash
claude mcp add --scope local web-search-via-agy -- uvx --from git+https://github.com/paulohgodinho/web-search-via-agy-mcp web-search-via-agy-mcp
```

Run `/mcp` inside Claude Code to check that it is connected.

To uninstall, use the scope you installed with:

```bash
claude mcp remove web-search-via-agy --scope user
```

### Using with Hermes

Install in Hermes using the CLI:

```bash
hermes mcp add web-search-agy --command uvx --args --from git+https://github.com/paulohgodinho/web-search-via-agy-mcp web-search-via-agy-mcp
```

Verify the connection:

```bash
hermes mcp test web-search-agy
```

To make this your default web search tool, add the following to your `~/.hermes/SOUL.md` file:

```markdown
- **Web search:** Use agy MCP tool (`mcp__web_search_agy__search_web_json`) as primary search method. Fall back to built-in `web_search` only if agy is unavailable or errors.
```

Now every Hermes session will prefer the agy web search over the default backend. Use it naturally in chat:

```
Search for Rio de Janeiro using the agy web search MCP tool
```

To uninstall from Hermes:

```bash
hermes mcp remove web-search-agy
```

## What it does

Gives Claude web search through `agy`. Ask Claude to search with it, and it returns a list of results, each with a title, summary and URL.

| Tool | Parameter | Default | Description |
|---|---|---|---|
| `search_web_json` | `query` | required | What to search for (up to 500 characters) |
| | `max_results` | 5 | Number of results (1 to 10) |
| | `resolve_urls` | true | Turn redirect links into the final URLs |

During a search, `agy` is restricted to web search: it is not allowed to run commands or access your files. Results come from the web, so treat them as untrusted.

Tested on Windows with `agy` 1.5.24. This is an unofficial project, not affiliated with Google.

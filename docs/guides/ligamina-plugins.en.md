# Ligamina Plugins for Three Ecosystems

[中文](ligamina-plugins.md) | English · [User Guides](README.en.md)

Scope: use the **text commands** of native NoneBot, Koishi and AstrBot plugins through a separately running [Ligamina](https://github.com/Enoa-devteam/Ligamina). To stella, Ligamina is an ordinary Streamable HTTP MCP server; the two share no code, process or dependencies. See the [engineering plan](../plans/2026-12-06-ligamina-plugin-runtime-plan.md) for design and phases.

## Current scope

| Available | Not yet provided |
| --- | --- |
| Plugin commands declared as capabilities, called through routing or explicit execution, reply text forwarded as-is | Group messages reaching plugins directly, plugin-initiated messages (events / Gateway) |
| One daemon runs three native Hosts; a crashed Host restarts and recovers automatically | Rich media results such as images or files |
| stella reconnects automatically after a daemon restart or session expiry, without restarting the bot | Networked plugins, plugin state that survives restarts |
| Allowlists: Ligamina limits executable commands, stella limits routable commands | Native Windows isolated Workers, WebUI plugin management |

Every call runs in a temporary private virtual conversation inside Ligamina: plugins see no real group identity or member information and send nothing to QQ; messages sent after the command finishes are not part of the result. Third-party plugins run only in isolated Docker Workers on Linux (including WSL2): no network, read-only sources, tmpfs scratch space. Model routing choices, real QQ/WebChat delivery and the Windows product experience have not been accepted yet.

## Prepare Ligamina

On Linux or WSL2, install Docker Engine, uv 0.12.5, Python 3.12 and Node 24, then follow its [plugin installation guide](https://github.com/Enoa-devteam/Ligamina/blob/main/docs/guides/plugin-installation.md) from the Ligamina repository root. Keep the work directory on the Linux filesystem, not under `/mnt/<drive>`:

```bash
export LIGAMINA_PLUGIN_INSTALL_WORK="$HOME/.local/share/ligamina/plugin-installation"
python3 samples/plugin-installation/prepare.py nonebot
python3 samples/plugin-installation/prepare.py koishi
python3 samples/plugin-installation/prepare.py astrbot
# Three Hosts in one daemon behind one endpoint (http://127.0.0.1:26780/mcp)
python3 samples/plugin-installation/configure.py --host nonebot --host koishi --host astrbot
cargo build --locked -p ligamina-cli
target/debug/ligamina-cli daemon --config "$LIGAMINA_PLUGIN_INSTALL_WORK/combined/daemon.json"
```

Repeating `--host` needs a Ligamina version that includes it; older versions run one daemon per Host, and stella then configures three MCP servers. The client token is `LIGAMINA_MCP_TOKEN` in `combined/client.env` (mode 0600). On SIGTERM or Ctrl-C the daemon closes MCP sessions first and then stops each Host.

## Configure stella

1. Set `MCP_ENABLED=true` in `.env` and provide `LIGAMINA_MCP_TOKEN` in the bot process environment (the value lives only in the environment, never in a config file).
2. Copy [`config/mcp.example.toml`](../../config/mcp.example.toml) to `STELLA_HOME/config/mcp.toml`. Loopback URLs bypass the system proxy automatically.
3. List the current tool names: run `python3 samples/plugin-installation/mcp_client.py --host combined --list` in the Ligamina repository. Chinese command names are sanitized with a hash suffix (for example `cmd.koishi-demo.___-10ca9b67`); match them by the original command name in the description.
4. Write `STELLA_HOME/config/capabilities/ligamina.toml` after [`config/capabilities/ligamina.toml.example`](../../config/capabilities/ligamina.toml.example): one capability per command, `direct_reply = "tool_output"`, examples phrased the way users ask. Add tools that natural language should trigger to `allowed_tools`.
5. Restart the bot. `call_timeout` should exceed the roughly 30-second upstream command deadline and stay below `COMES_TOOL_TIMEOUT`.

## Verify

```bash
STELLA_LIGAMINA_LIVE_URL=http://127.0.0.1:26780/mcp LIGAMINA_MCP_TOKEN=<token> \
  python -m pytest tests/capability/providers/test_mcp_ligamina_live.py
```

The tests use stella's real Manager, capability loading, Provider Runtime and tool execution path. They cover calls into all three ecosystems, allowlists, argument errors, and provider removal and restoration after a Host crash. With `STELLA_LIGAMINA_LIVE_RESTART_CMD` set to a daemon restart command they also verify recovery after a daemon restart. Without the URL the whole file is skipped.

## Operations

- **Disable / enable a plugin**: Ligamina has no hot reload. Run `set_plugin.py --host <host> --profile combined disable|enable` on the Ligamina side and restart the daemon; stella removes or restores the matching capability once the catalog changes, leaving the declaration on disk untouched.
- **Host crash**: the daemon restarts that Host; only its capabilities are unavailable meanwhile.
- **Rollback**: set `[servers.ligamina] enabled` to `false` or remove the declarations, restart the bot, then stop the daemon. Conversations and memory are unaffected. Side effects plugins already caused are not undone.

## Troubleshooting

| Symptom | Cause and action |
| --- | --- |
| Server degraded with a TaskGroup error in `last_error` | Daemon not running or wrong token; confirm with `mcp_client.py --list` on the Ligamina side |
| Tool "not in the catalog" | The name was not copied from the live list, or the plugin is not loaded / disabled; right after a Host restart it recovers within seconds |
| Reply starts with `invalid arguments:` | Arguments do not match the tool schema; plugin commands usually take only the `arguments` text |
| Log line `Session termination failed: 202` | The MCP Python SDK and the rmcp library used by Ligamina disagree on the DELETE status code; the session is closed and the line can be ignored |

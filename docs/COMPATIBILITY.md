# Gateway compatibility

Compatibility changes happen before sending, never as automatic retries. They match the actual
upstream hostname and resolved model. Unknown combinations pass through. Unrelated JSON bytes,
tool schemas and inputs, thinking signatures and headers remain unchanged.

| Option (default true) | Exact scope | Adjustment |
| --- | --- | --- |
| `loki_context_management_compat` | DF / Opus 5.5 | Omit the exact rejected keep-all-thinking directive |
| `loki_thinking_display_compat` | DF / Opus 5.5, streaming adaptive thinking | Omit the reproduced `display=updates` and `thinking-display-updates-2026-08-18` beta pair |
| `loki_cache_ttl_compat` | PROD / Opus 5.5 | Shorten protocol `ephemeral` cache TTL from `1h` to `5m` |
| `loki_tool_search_beta_compat` | PROD / any model | Rename the `anthropic-beta` value `tool-search-tool-2025-10-19` to `advanced-tool-use-2025-11-20`; header only |
| `loki_fallback_credit_beta_compat` | PROD / any model | Drop dated `fallback-credit-*` values from `anthropic-beta`; header only |
| `loki_prompt_too_large_compat` | PROD / any model, Messages API | Return the exact prompt-scan `413` as `400` "prompt is too long" so Claude Code compacts |
| `loki_count_tokens_compat` | PROD / any model, `/v1/messages/count_tokens` | Return a local `404` (`not_found_error`) without calling upstream |

PROD and DF refer to the exact allowed gateway hosts in `src\app_config.py`. The backend comes from
the signed-in Copilot Code provider. Local configuration does not grant backend or model access.

## Long-lived cache error

On 2026-11-04, a paired minimal PROD Opus 5.5 test returned 400 for `ttl=1h` and 200 for the
identical request with `ttl=5m`. After the patch, non-streaming and streaming desktop-route requests
sent with `1h` both returned 200 and the expected synthetic reply.

The workaround visits only protocol cache locations: root automatic cache control, system blocks,
tool definitions, message content blocks and nested tool-result content. It keeps caching enabled,
shortens retention, leaves unknown TTLs unchanged and does not edit saved conversations.
Diagnostics record only `cache_ttl_compat_applied` and counts.

## Refused tool-search beta

On 2026-11-09, PROD answered 400 "The requested anthropic-beta feature is not supported." to the
`tool-search-tool-2025-10-19` value that Claude Code sends in gateway mode (Claude Desktop Code
sessions). The identical request with `advanced-tool-use-2025-11-20`, the value Claude Code sends to
first-party endpoints, returned 200 and honoured `defer_loading` and `tool_reference`. Paired probes
covered Opus 5.5, Sonnet 5.5, Sonnet 5 and Haiku 5.5. The rename is not limited to those models:
the refusal concerns the header value, and every probed model refused the original and accepted the
replacement. DF was not tested and is not adjusted. Without
the rename Claude Code turns tool search off and resends every MCP tool in full. Details:
[MCP tool search](TOOL-SEARCH.md).

The workaround replaces only that exact value in the header, in place, and drops it instead when the
replacement is already present. Other values keep their text and order; the request body is not
changed. Diagnostics record `tool_search_beta_compat_applied`, and `beta_tool_search` now counts
`tool-search-tool-*`. Any remaining upstream refusal of a beta value is recorded as
`upstream_beta_unsupported` on `upstream_http_error`, without the value or the message.

## Refused fallback-credit beta

Claude Code adds `fallback-credit-2026-06-01` to some requests. In the gateway logs of 2026-12-06 and
2026-12-07 (PROD), all 114 upstream `400` responses "The requested anthropic-beta feature is not
supported." carried that value, and no accepted request did. Claude Code then resent the request
without it and succeeded, so every such request cost an extra round trip. The beta concerns Anthropic
account credits, which the Copilot gateway does not have, so it is dropped before sending.

Only whole dated values (`fallback-credit-YYYY-MM-DD`) are removed, including future dates of the same
family; other values keep their text and order, and when nothing remains the header is not sent. The
request body is not changed. DF was not observed and is not adjusted. Diagnostics record
`fallback_credit_beta_compat_applied`; `beta_fallback_credit` reflects the header actually sent.

## Prompt scan limit and context overflow

Probes on 2026-11-09 (PROD, Opus 5.5, single plain-text prompts; 11 refused requests and 3
accepted ones, about 1.09M billed input tokens in total):

| Request | Result |
| --- | --- |
| prompt text of about 2.0 MB or more (bodies of 2,005,444 bytes and up), any token count | `413` `prompt_dlp_content_too_large`: "The request text exceeds the configured prompt data protection scan limit." |
| 2.8 MB of one repeated word, far below the token window | same `413`: the limit is on text size, not tokens |
| 976,191 input tokens, `max_tokens` 64000 (1.38 MB) | 200: `max_tokens` does not count against the window |
| about 1.01M input tokens and more, below the scan limit | `400` `invalid_body`: "Upstream rejected the request." |

Claude Code shows the `413` as "Request too large (max 32MB)" and does not compact; a long
Code session with large tool results reaches the scan limit (about 2.74 MB request bodies on the
affected machine) before the 1M token window. Claude Code 2.1.317 compacts reactively on a `400`
whose message contains "prompt is too long" or the token `capability_rejected: prompt_too_long`,
also when the summarization request itself is too large (it then drops the oldest messages). The
proxy therefore returns exactly that `413` (code and message) as such a `400` on the Messages API;
the message carries no token counts, because the limit is not in tokens. Diagnostics record
`prompt_too_large_compat_applied` on `upstream_http_error`; the upstream code stays visible as
`upstream_error_code`.

The `400` for prompts over the token window is not rewritten: its message and code are the generic
ones PROD uses for other rejections too, so it cannot be told apart reliably. Claude Code's own
auto-compaction at its effective window (980,000 tokens for Opus 5.5 in its debug log) normally prevents it.

## Unsupported token counting

Gateway logs (2026-12-07) and live probes (2026-12-10, 2026-12-14) showed that PROD Loki's front door
(`loki.delve.office.com`) rejects every `/v1/messages/count_tokens` request with HTTP `404`
(`{"Error":{"Code":"NonExistentApi",...}}`, about 170 requests per hour during active Claude Code
sessions). Anthropic's LLM gateway protocol marks `count_tokens` as optional; on `404`, Claude Code
falls back to local character estimation.

With `loki_count_tokens_compat` enabled (default `true`), the proxy short-circuits
`/v1/messages/count_tokens` (including the `/desktop/v1/messages/count_tokens` route) for PROD only,
returning a local Messages `404` (`not_found_error`) with `x-should-retry: false` after normal request
validation, model resolution and local credential expiry checks, without contacting upstream. DF and
other upstream hosts pass through unchanged. Locally short-circuited `404` replies are not recorded in
the local usage store or `proxy-errors.log` (not counted as upstream errors or failed requests);
`proxy.log` records `local_compat_response` and `request_finished` with
`count_tokens_compat_applied: true`, `upstream_status: 0` and `outcome: "unsupported"`.

Set an option to `false` in a local `proxy-options.json` in the installation root (untracked; unspecified options keep their defaults) and rerun `Install.cmd -NoPull` to restart the proxy.
After an upstream fix, verify the original request with compatibility disabled before removing its exception.
Do not generalize one model's probe to every model, feature or full context capacity.

## Upstream errors

Claude Code recovers from many rejections by matching the upstream's error wording and codes, and
reads `request-id`, `retry-after` and `x-should-retry` to decide whether and when to retry
([gateway compatibility guide](https://code.claude.com/docs/en/llm-gateway-protocol#response-headers)).
On the Messages API (`/v1/messages`, `/v1/messages/count_tokens`, including the `/desktop` route), an
upstream error is therefore returned as follows:

- A Messages error body (`{"error": {"type": ..., "message": ...}}`) keeps its status and its whole
  `error` object, including `code` and `details` such as `details.error_code =
  auto_mode_gateway_check_retired`, with which the API ends Claude Code's built-in Auto mode check.
  PROD omits the top-level `"type": "error"`, which is added. The upstream credential and any JWT in
  the body are redacted.
- Any other body (for example the gateway front door's `{"Error": ...}` 404 for `count_tokens` when
  `loki_count_tokens_compat` is disabled) keeps the status inside the proxy's own error envelope, as
  before.
- `401` and `403` keep the proxy's sign-in guidance, and the prompt-scan `413` keeps its rewrite above.
- `request-id`, `retry-after` and `x-should-retry` are forwarded when the upstream sends them as
  printable values; PROD sends `Request-Id` on every response and `X-Should-Retry: false` on its `400`.
  No other upstream header is forwarded, and the proxy's own `502`/`504` add none.

The OpenAI-compatible route keeps the proxy's own error envelope. The usage log and portal record the
more specific `details.error_code` in place of `code`, and `upstream_http_error` diagnostics carry
`upstream_error_detail_code` (`auto_mode_gateway_check_retired`, `other` or `absent`).

## Outbound proxy

By default the proxy connects to the gateway directly and ignores `HTTPS_PROXY`.
To send gateway traffic (model requests, the `/models` catalog and Microsoft sign-in via MSAL)
through an HTTP proxy, run `Install.cmd -UpstreamProxy http://host:port` (`none` restores direct;
`-SignInBypassProxy On|Off` sets the sign-in exception). The installer saves `upstream_proxy` in the local
`proxy-options.json` and also uses it for runtime downloads and pip. The saved form is:

```json
{"upstream_proxy": "http://user:password@proxy.example:8080"}
```

Only `http://host[:port]` proxies are supported (default port 80); HTTPS is tunnelled with `CONNECT`,
so TLS to the gateway stays end to end. Credentials are optional, percent-encode special characters,
and are sent only to the proxy as Basic `Proxy-Authorization`. The URL is never logged or reported;
`/health` and diagnostics show only `upstream_proxy_configured`. Windows WAM broker sign-in follows
the system proxy settings. After editing the file by hand, rerun `Install.cmd -NoPull` to apply.

To keep Microsoft sign-in off the proxy while gateway traffic still uses it, also set
`"sign_in_bypass_proxy": true` (default `false`: sign-in uses `upstream_proxy` too). Sign-in then
connects as it would without this option configured.

## Optional backend configuration

`Configure Copilot Client.cmd` saves `COPILOT_BYOK_BACKEND=loki-sdf` for the current user.
Use only when intended and authorized for that backend; it is unnecessary for normal PROD operation.
It does not enable Code or grant access. Save work and fully restart Copilot to inherit the change.
`Check Copilot Client.cmd` reads configured values; `Restore Copilot Client Defaults.cmd` removes
the user override. Machine policy and application defaults may still apply.

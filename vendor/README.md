# Gateway client

`gateway_access.py` is the client used in desktop mode to reach an AI gateway:
the signed-in user's Google token is exchanged for a gateway session, the gateway
checks its allowlist and forwards Gemini requests, so no provider API key is
stored on the user's computer.

`lecture_trimmer/integrations/gateway.py` loads a separate instance of this file
for each login. To use a different gateway, replace the file or set
`TRIMMER_GATEWAY_KIT` to your own client that defines the same names
(`APP_NAME`, `PROXY_BASE_URL`, `new_task_id`, `check_allowed_status`,
`gemini_generate`, `gemini_native`, `_post`, `_sessions`, `_sessions_lock`).

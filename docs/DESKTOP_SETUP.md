# Desktop mode: Google sign-in + AI gateway

Run the commands in this guide from the repository root.

Desktop mode runs the studio on your own computer at `http://127.0.0.1:7861`.
People sign in with Google, and every AI request goes through an **AI gateway**
you run, so no provider API key is ever stored on a user's computer. The gateway
checks its own allowlist, calls Gemini and reports usage and cost. The hosted HTTPS
`google-sheet` mode is separate (see [AUTH_SETUP.md](AUTH_SETUP.md)).

## 1. The gateway

`vendor/gateway_access.py` is the client. It expects these JSON endpoints:

| Endpoint | Purpose |
|---|---|
| `POST /api/session` | Exchange the user's Google ID token for a short-lived gateway session |
| `POST /api/allowlist` | `{"app"}` → `{"allowed": true/false}` for the signed-in user |
| `POST /api/gemini/generate` | Gemini `generateContent` request, Gemini-shaped reply plus usage |
| `POST /api/gemini/native` | Same, request and reply passed through unchanged (word timings) |

Point the app at it in `.env`:

```dotenv
TRIMMER_GATEWAY_URL=https://gateway.example.com
TRIMMER_GATEWAY_APP=Lecture_Trimmer          # app name the allowlist checks
TRIMMER_ALLOWED_EMAIL_DOMAIN=example.org     # optional first filter; empty = any account
```

A gateway with a different protocol can be used by writing your own client with the
same names and setting `TRIMMER_GATEWAY_KIT=path/to/client.py`.

## 2. Google Cloud settings

1. Create an OAuth client of type **Desktop app** (the app uses a loopback callback
   and PKCE; do not use a Web client or a service account).
2. Under **Data Access**, request only `openid` and `.../auth/userinfo.email`.
3. If the consent screen is External and in Testing, add your test users.
4. The gateway must accept ID tokens issued for this client ID (its audience).

## 3. Configure and start

Save the downloaded JSON in the project folder (it is git-ignored and never served),
then add to `.env`:

```dotenv
TRIMMER_AUTH=desktop
TRIMMER_DESKTOP_OAUTH_FILE=client_secret_YOUR_DESKTOP_CLIENT.json
```

```powershell
python app.py --auth desktop --host 127.0.0.1 --port 7861
```

Open `http://127.0.0.1:7861` and click **Sign in with Google in your browser**.

## What is enforced

- Google ID tokens are checked for signature, issuer, audience, verified email,
  expiry, nonce and (if set) the allowed domain. OAuth state is single-use.
- Each login gets its own gateway client instance and token cache, kept in memory;
  cookies hold only opaque session IDs. Sessions last up to eight hours.
- The gateway allowlist is checked at login and before each new lecture, and at
  most every 60 seconds while signed in. Failed checks deny access.
- Every lecture uses one task ID, so the gateway can report cost per lecture.
  Error reports keep only status, category and request ID, never response bodies,
  tokens or lecture content.
- Speech recognition uses Gemini Transcribe through the gateway, or Groq Whisper
  with `GROQ_API_KEY` when no gateway session is available.

Use **Check gateway connection** in the app before a long lecture: it sends a tiny
text request and one synthetic classification request, and saves a safe report
under `temp/gateway_diagnostics/`.

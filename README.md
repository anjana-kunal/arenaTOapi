# Arena2API

Proxies 300+ models from [arena.ai](https://arena.ai) through an **OpenAI-compatible API**.

## Technical Principles

### Overall Architecture

```mermaid
graph LR
    Client["OpenAI Client<br/>(SDK / curl / any tool)"]
    Server["Python Proxy Server<br/>localhost:9090"]
    Ext["Chrome Extension<br/>(inside arena.ai page)"]
    Arena["arena.ai API"]

    Client -- "OpenAI format request<br/>POST /v1/chat/completions" --> Server
    Ext -- "Periodic push of token / cookies / models<br/>POST /v1/extension/push" --> Server
    Server -- "arena.ai format request<br/>with real token + cookies" --> Arena
    Arena -- "SSE Stream Response<br/>(a0: / ag: / ad: prefix)" --> Server
    Server -- "OpenAI SSE format<br/>data: {choices: [...]}" --> Client
```

### Extension Internal Communication

The Chrome extension consists of three layers of scripts, using message bridging for cross-world communication:

```mermaid
sequenceDiagram
    participant I as injector.js<br/>(MAIN World)
    participant C as content.js<br/>(ISOLATED World)
    participant B as background.js<br/>(Service Worker)
    participant S as Python Server

    Note over I: Page loaded
    I->>I: Extract models (Next.js data)
    I->>I: Extract cookies (document.cookie)
    I->>C: window.postMessage({type: INIT})
    C->>B: chrome.runtime.sendMessage({type: PAGE_INIT})
    B->>B: Merge cookies + Store models
    B->>S: POST /v1/extension/push

    Note over B: Request new token periodically
    B->>C: sendMessage({type: NEED_TOKEN})
    C->>I: window.postMessage({type: GET_TOKEN})
    I->>I: grecaptcha.enterprise.execute(SITEKEY)
    I->>C: window.postMessage({type: TOKEN_OK, token})
    C->>B: sendMessage({type: NEW_TOKEN, token})
    B->>S: POST /v1/extension/push
```

### Request Processing Flow

When a client initiates a `/v1/chat/completions` request:

```mermaid
flowchart TD
    A["Client Request<br/>POST /v1/chat/completions"] --> B{Is extension connected?}
    B -- "No (last_push > 120s)" --> B1["Return 503"]
    B -- Yes --> C{Does model exist?}
    C -- No --> C1["Fuzzy match model name"]
    C1 -- Still not found --> C2["Return 404 + Available models list"]
    C1 -- Found --> D
    C -- Yes --> D["Build arena.ai request body"]
    D --> E["Generate UUIDv7 (eval_id)"]
    E --> F["Concatenate multi-turn chat history"]
    F --> G["Pop reCAPTCHA V3 token from pool"]
    G --> H["Assemble headers<br/>(cookies + auth + UA)"]
    H --> I["POST arena.ai/nextjs-api/stream/create-evaluation"]
    I --> J{stream parameter?}
    J -- true --> K["Parse SSE line by line → Convert to OpenAI chunk format"]
    J -- false --> L["Accumulate all content → Return full OpenAI response"]
```

### Key Technical Points

| Feature | Description |
|-------|------|
| **reCAPTCHA V3 Bypass** | The extension calls `grecaptcha.enterprise.execute()` in the real browser environment to obtain a high-scoring token (valid for ~2 mins). |
| **Dual World Injection** | `injector.js` runs in the MAIN world to access page globals (grecaptcha, Next.js data); `content.js` runs in the ISOLATED world to access Chrome APIs. |
| **Cookie Fragmentation Handling** | arena.ai's auth cookie might be fragmented as `arena-auth-prod-v1.0` + `arena-auth-prod-v1.1`, the server automatically concatenates them. |
| **Token Pool Management** | Maintains a rolling pool of up to 10 V3 tokens, automatically refilling and cleaning up expired tokens (>120s). |
| **SSE Protocol Conversion** | arena.ai uses custom prefixes (`a0:` text, `ag:` reasoning, `ad:` done, `a2:` heartbeat/image, `a3:` error), which the server converts to standard OpenAI SSE format. |
| **Automatic Model Discovery** | Extracts `initialModels` from Next.js's `__NEXT_DATA__` or `__next_f` to auto-categorize text / image / vision models. |

## Quick Start

### Prerequisites

- Python 3.8+
- Chrome or Firefox Browser
- An [arena.ai](https://arena.ai) account (free registration)

### Step 1: Start the Server

```bash
pip install -r requirements.txt
python server.py
```

The server listens on `http://localhost:9090` by default, waiting for the extension to connect upon startup.

### Step 2: Install Browser Extension

#### Chrome Extension

1. Open Chrome, enter `chrome://extensions/` in the address bar.
2. Enable **Developer mode** in the top right corner.
3. Click **Load unpacked**.
4. Select the `extension/` directory from the project.

#### Firefox Extension

1. Open Firefox, enter `about:debugging#/runtime/this-firefox` in the address bar.
2. Click **Load Temporary Add-on**.
3. Select the `extension-firefox/manifest.json` file from the project.

### Step 3: Connect to Arena.ai

1. Click the extension icon, click the **Open Arena.ai** button (or manually open `https://arena.ai/?mode=direct`).
2. Wait for the page to fully load (about 3-5 seconds).
3. Click the extension icon again, ensure the following statuses are all green:
   - **Server** → Connected
   - **Arena Tab** → Active
   - **Auth Cookie** → Yes
   - **Models** → Count > 0

### Step 4: Call API

```bash
# View all available models
curl http://localhost:9090/v1/models

# Non-streaming chat
curl http://localhost:9090/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -d '{
    "model": "GPT-4o",
    "messages": [{"role": "user", "content": "Hello!"}]
  }'

# Streaming chat
curl http://localhost:9090/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -d '{
    "model": "Claude 3.5 Sonnet",
    "messages": [{"role": "user", "content": "Hello!"}],
    "stream": true
  }'
```

### Use with OpenAI SDK

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:9090/v1",
    api_key="your-custom-api-key",  # Custom API keys are supported
)

# Streaming output
response = client.chat.completions.create(
    model="GPT-4o",
    messages=[{"role": "user", "content": "Hello!"}],
    stream=True,
)

for chunk in response:
    if chunk.choices[0].delta.content:
        print(chunk.choices[0].delta.content, end="")
```

### Supported Clients

This service is compatible with the following clients and API gateways:

- **OpenAI SDK** - Standard OpenAI format
- **Claude Code** - Anthropic Claude client
- **Gemini API** - Google Gemini client
- **Codex** - OpenAI Codex client
- **OpenCode** - Open source coding assistant
- **NewAPI** - OpenAI API gateway
- **OneAPI** - Unified API gateway
- **Cursor / Cline / Windsurf** - AI coding agents

The server will automatically detect the client type (via User-Agent) and adapt the response format accordingly.

## API Endpoints

| Endpoint | Method | Description |
|------|------|------|
| `/v1/models` | GET | List all available models (OpenAI format) |
| `/v1/chat/completions` | POST | Chat completions, supports `stream: true/false` |
| `/v1/api-keys` | GET, POST, DELETE | Manage custom API keys |
| `/v1/extension/push` | POST | Extension pushes token/cookies/models (Internal use) |
| `/v1/extension/status` | GET | View extension connection status and token pool info |
| `/health` | GET | Health check |

## Configuration

### Server

| Environment Variable | Default Value | Description |
|---------|--------|------|
| `PORT` | `9090` | Server listening port |
| `ARENA2API_API_KEY` | Auto-generated | Optional override for the default API key |
| `DEBUG` | - | Set any value to enable debug logs |

### Extension

Click the extension icon, in the popup you can:
- Modify the **Server URL** (default `http://127.0.0.1:9090`).
- Manage **API Keys** to add, generate, or delete custom keys.

### Chrome vs Firefox Differences

| Feature | Chrome Extension | Firefox Extension |
|------|------------|-------------|
| Manifest Version | V3 (Service Worker) | V2 (Background Script) |
| API Namespace | `chrome.*` | `browser.*` (compatible with `chrome.*`) |
| Directory | `extension/` | `extension-firefox/` |

## Project Structure

```
arena2api/
├── server.py              # FastAPI proxy server (OpenAI format conversion + arena.ai calls)
├── api_keys.json          # Persisted API keys
├── requirements.txt       # Python dependencies (fastapi, uvicorn, httpx)
├── extension/             # Chrome Extension (Manifest V3)
│   ├── manifest.json      # Extension manifest (permissions, script injections)
│   ├── background.js      # Service Worker — token pool management, cookie refresh, periodic push
│   ├── content.js         # Content Script (ISOLATED) — injector ↔ background message bridge
│   ├── injector.js        # Page Script (MAIN) — reCAPTCHA calls, model extraction, cookie reading
│   ├── popup.html/js      # Extension popup UI (status monitoring, key management, manual actions)
│   └── icons/             # Extension icons
├── extension-firefox/     # Firefox Extension (Manifest V2)
│   └── ...                # Similar structure to Chrome extension
└── README.md
```

## FAQ

### Extension status shows Disconnected

Ensure the Python server is running and the port is correct. The extension automatically pushes data periodically. You can also click the **Push** button to manually trigger it.

### Model list is empty

Ensure the arena.ai page is fully loaded. The model list is extracted from the Next.js data on the page. Try refreshing the arena.ai page.

### Requests return 503

If the extension hasn't pushed data for a while, the server determines the connection is lost. Check if the arena.ai tab is still open, or reopen the page.

### Request fails due to insufficient tokens

reCAPTCHA tokens are valid for about 2 minutes. The extension now aggressively refreshes them automatically. If a large number of requests exhaust the token pool in a short time, wait a few seconds for it to recover.

## Important Notes

- **Keep the arena.ai tab open** — The extension relies on the page environment to get reCAPTCHA tokens.
- **Free to use** — arena.ai itself is free, this tool only performs protocol format conversion.
- **Model Names** — Use the original names from arena.ai (e.g. `GPT-4o`, `Claude 3.5 Sonnet`). View the full list via `/v1/models`.
- **Local Use Only** — The server listens on `0.0.0.0` by default. Please pay attention to network security in production environments.

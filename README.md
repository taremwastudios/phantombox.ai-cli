# phantombox.ai-cli

AI in a box. 
Note: This is only for early development reference, many things still do not work as promised or as expected, test carefully. And remember, this version does not merely, for itself prove what PhantomBox is or what it is set to be, so stay tuned.

## Install

```bash
pipx install git+https://github.com/taremwastudios/phantombox.ai-cli.git
```

Usage
```
phantombox setup
phantombox pull <model-url>
phantombox chat <model>
```

## Tools & Internet Search

Active models in phantombox chat have access to local workspace tools and live internet search:
- **`internet_search`**: Live DuckDuckGo search returning page titles, URLs, and summaries. Models use this to retrieve fresh facts, verify technical documentation, or check current events to prevent hallucination. Search results are injected directly to the model context and not dumped as raw output to the user. Instead, an indicator such as `🔍 Searched 7 pages` is displayed in chat.
- **`list_dir`**: List directory contents in the scoped `phantombox-dir`.
- **`read_file`**: Read file contents inside `phantombox-dir`.
- **`create_file`**: Create a file with full initial content.
- **`create_folder`**: Create folders inside `phantombox-dir`.
- **`write_file`**: Overwrite or write complete content to a file.
- **`edit_file`**: In-place text replacement in an existing file.
- **`run_command`**: Execute a shell or terminal process safely inside `phantombox-dir`.

Additional built-in tools: `search_files` (grep-style content search), `get_file_info`, `copy_file`, `move_file`, `delete_file`, `compress_archive`, `extract_archive`, `git_status` / `git_diff` / `git_log` / `git_commit` / `git_branch` / `git_checkout`, `run_python`, `run_node`, `web_fetch`, `get_weather`, `get_system_info`, `check_port`, `get_env`, `calculate`, `convert_units`, `timezone_convert`, `generate_uuid`, `hash_text`, `get_current_datetime`, `todo`, `memory`, and `call_subagent`.

### How Models Use Tools
Smaller models can be prone to hallucination (e.g. inventing tool outputs or claiming to have saved files when they only printed markdown code blocks). Phantombox enforces strict system prompt instructions:
1. **Always use standard function calls**: Models must invoke tool schemas rather than simulating text outputs.
2. **Execute when writing code**: When asked to save or write code, models must execute `create_file` or `write_file` with the full content.
3. **Verify before assuming**: Models inspect files using `list_dir` and `read_file` instead of guessing file contents.
4. **Internet search for facts**: When uncertain about facts, documentation, or recent events, models call `internet_search`.
5. **Run terminal processes**: When executing tests, scripts, builds, or system processes, models invoke `run_command`.

### Dynamic Tool Discovery (Plan & Build)
Build mode no longer sends the whole toolbox on every turn. The model starts with five small control tools:

- **`search_tools`**: search by capability keywords (e.g. `["read file"]`, `["run tests"]`, `["git", "diff"]`). Matched tools become callable on the next step.
- **`all_tools`**: one-shot fallback for the full catalog when a search finds nothing.
- **`search_skill`** / **`load_skill`**: find and read one skill playbook.
- **`todo`**: the Analyze/Planner/Coder/Reviewer task ledger.

If a capability is absent from `all_tools`, the model is instructed to say it does not exist and offer an alternative instead of looping on search. Repeated searches for the same keywords are blocked by the runtime.

### Skills
Skill playbooks live in `src/phantombox/skills/<name>/skill.md`. The first batch covers code generation, explanation, debugging, refactoring, review, tests, documentation, APIs, databases and regex. Adding a new directory with a `skill.md` makes it searchable after a restart, without a code change. Only a skill the model explicitly loads contributes its full instructions to context.

### Task Modes (`/mode`)
Every mode is a job category with its own persona, system prompt and toolbox. Switch with `/mode <name>` or `/mode --list`:

| Mode | Gate | Toolbox | Purpose |
|------|------|---------|---------|
| **Chat** | ungated | `internet_search` | Friendly general conversation, any model |
| **Learn** | benchmark ≥ 70 | `read_file` | Senior-engineer explanations of code, systems and ideas |
| **Ask** | ungated | none | Quick direct answers with no machine access |
| **Debug** | benchmark ≥ 70 | read + `run_command` + `edit_file` | Find why something is broken and prove the fix |
| **Review** | benchmark ≥ 70 | read-only | Severity-graded critique with `path:line` citations |
| **Build** (default) | ungated, score-labelled | full catalog | Plan & Build: Analyze → Planner → Coder → Reviewer |

- Gated modes use SWE-bench / MMLU-Pro scores: a cloud model is only selectable when its recorded score clears the threshold; unranked models never qualify and unranked is reported honestly, never guessed.
- Build labels every cloud model Recommended / Medium / Poor / Not Recommended from its benchmark so the trade-off is visible.
- `/tasks` (or clicking Tasks in the prompt box) shows the Plan & Build task ledger during a build turn.

### Plan & Build Phases and Tasks
Build mode runs the selected model through four phases in one turn:

1. **Analyze** - reads the user's request first. If it contains a concrete build instruction, it opens the task list and moves to planning; if not (for example, just "hello"), it asks for the specific thing to build and stops.
2. **Planner** - reads the existing code, rewrites the task list, and produces a short plan.
3. **Coder** - implements the plan, updating the task list as steps complete and verifying with real commands.
4. **Reviewer** - inspects the result, rewrites the task list for review, and reports findings by severity without editing.

The prompt-box footer shows `Planner · Tasks 2/5 ◑` while the turn runs; click it (or run `/tasks`) to open the list.

### Settings & Controls
Inside chat, you can configure permissions, search, thinking, and generation controls:
- `/settings` - Open interactive permissions & tool scope settings
- `/settings search <on|off>` (or `/search on|off`) - Toggle live internet search
- `/stop` (or press `Esc`) - Stop the model from answering immediately
- `/models --thinking <yes|no>` - Toggle deep reasoning / thinking mode (or `/thinking yes|no`)
- `/compress` - Summarize the conversation into a compact context block
- `/clear` (or `/clear --keep-context`) - Reset the conversation, optionally keeping context
- Sending a new message while the model is replying automatically interrupts the previous answer and starts processing the new prompt.

## Cloud Model Providers (`/providers`)

Connect cloud AI model providers directly into Phantombox chat:
- **Command**: Run `/providers --connect` in chat to open the provider connection modal.
- **Supported Providers**:
  - **PhantomBox Router**: no key required, zero-friction Smart Router (see below)
  - **OpenRouter**: 200+ models (Claude, GPT-4o, Llama 3.3, DeepSeek R1, Qwen 2.5)
  - **Groq**: Ultra-fast LPU inference (Llama 3.3 70B, DeepSeek R1 Distill, Mixtral)
  - **Anthropic Claude**: Claude 3.7 Sonnet, Claude 3.5 Sonnet, Claude 3.5 Haiku
  - **OpenAI**: GPT-4o, GPT-4o-mini, o1, o3-mini
  - **Google Gemini**: Gemini 2.0 Flash, Gemini 1.5 Pro & Flash
  - **Qwen / DashScope**: Qwen-Max, Qwen-Plus, Qwen2.5-Coder
  - **DeepSeek**: DeepSeek-V3, DeepSeek-R1
  - **Mistral AI**: Mistral Large, Codestral

### How to Connect & Switch Models
1. In chat, type `/providers --connect`.
2. Select any provider from the list and press `Enter`.
3. Paste your API key and press `Enter` to save (or click Disconnect to remove a key).
4. Type `/models` to open the model picker. The connected provider's model catalog will be populated alongside your local models.
5. Select any model to switch to it immediately. The prompt box footer status indicator will update to show the active model (e.g. `● openrouter/claude-3.7-sonnet` or `● groq/llama-3.3-70b-versatile`).

### Expanded Providers
The following additional providers are also available via `/providers --connect`:
- **AionLabs**: Specialized AI cloud inference (`aionlabs`)
- **Baseten**: Truss and vLLM production endpoints (`baseten`)
- **Azure AI**: Azure OpenAI and Model Catalog (`azure`)
- **Amazon Bedrock**: AWS Bedrock foundational models (`bedrock`)
- **Atlas Cloud**: Serverless GPU AI inference (`atlascloud`)
- **AssemblyAI**: LeMUR LLM speech-to-reasoning engine (`assemblyai`)
- **AkashML**: Decentralized GPU inference (`akashml`)
- **Grok (xAI)**: Grok-2 and Grok-2 Vision (`grok`)
- **Baidu Qianfan**: ERNIE-4.0 and Qianfan models (`qianfan`)
- **NVIDIA NIM**: build.nvidia.com hosted open models — Llama, Nemotron, DeepSeek, Qwen (`nvidia`)
- **Hugging Face**: Inference Providers with thousands of open models (`huggingface`)
- **Z.ai GLM**: GLM-4 family models from Zhipu (`zglm`)
- **MiniMax**: MiniMax-Text-01 and abab foundation models (`minimax`)
- **DeepInfra**: Fast serverless inference for open LLMs (`deepinfra`)
- **SiliconFlow**: SiliconCloud high-speed open-model inference (`siliconflow`)
- **Sunbird AI**: African-language Sunflower models for Luganda, Swahili & more (`sunbird`)
- **Fikra Code**: Kenyan AI gateway with OpenAI-compatible inference at `https://api.fikraapi.co.ke/v1` (`fikracode`)
- **Opassum**: OpenAI-compatible AI gateway with a live model catalog (`opassum`)

Provider management commands:
- `/providers list` - list connected providers, key status and model counts
- `/providers --refresh` - re-fetch model catalogs now (bypasses the 24h cache)

### Chat Command & Context Usage Marker
- Run `phantombox chat` without arguments to launch directly. If a local model is running, it connects automatically; otherwise, it opens with `(no model selected)`.
- Real-time context window usage is displayed right after the active model name (e.g. `● groq/llama-3.3-70b-versatile 1k/131k (1%)`).
  - `< 10%`: **Green**
  - `<= 50%`: **Yellow**
  - `>= 90%`: **Red**
- Run `/clear` to reset conversation and clear context usage back to initial system prompt tokens.


## LAN AI Server & Mobile Receiver Architecture (/server)

PhantomBox features a built-in LAN/Hotspot AI Server that exposes your local and cloud AI models to mobile phones (Android / iOS) and other computers on the same network or mobile hotspot.

### Features
1. **Three-Tier User Privileges**:
   - **`all`**: Full administrative access. Can modify server configurations, create/delete users, alter system prompts, tool permissions, and chat with all models.
   - **`regular`**: Custom standard access. Can chat with models, configure user-level chat preferences (names, themes), but cannot touch server administrative/security settings or user management.
   - **`use-only`**: Strict model interaction only. Can send requests and chat with models; zero permissions to modify any settings.
2. **Network Discovery**:
   - Automatic UDP Broadcast Beacon (port 8444) allows mobile clients on the same WiFi or hotspot to auto-discover the desktop server without manually typing IP addresses.
   - Can be toggled on/off with `/server discoverable <on|off>`.
   - `/server scan [--global]` scans the network for other PhantomBox servers and shows device type.
3. **Cross-Server Chaining**:
   - Use `/server --connect <host:port> [user] [pass]` to link multiple laptops and desktops together, sharing model catalogs across machines.
4. **Signup Auth Modes**:
   - `/server config <open|approval|email>` sets how new users sign up on this host; `/server user --approvals` reviews pending signups.

### Commands in Chat:
- `/server`: View current server status, LAN IP address, registered users, and discovery state.
- `/server start [port]`: Start the LAN server (default port 8443).
- `/server close` (or `/server stop`): Stop and shut down the server.
- `/server logs [-n 50]`: View recent server log lines.
- `/server user <username> <password> <all|regular|use-only>`: Create or update a user with privilege level.
- `/server user rm <username>`: Delete a user.
- `/server user --approvals`: View and approve/deny pending signups.
- `/server users`: List all registered users.
- `/server discoverable <on|off>`: Toggle network broadcast discovery.
- `/server scan [--global]`: Scan the local network for other PhantomBox servers.
- `/server --connect <host:port> <user> <pass>`: Connect to another PhantomBox server.
- `/server sign-out`: End a remote session.
- `/server remotes`: List connected remote servers.
- `/server --signature`: Show Server Integrity Signature status (asks for the signature password on return).
- `/server --signature setup`: Create the digital signature (one-time password, asked on first run).
- `/server --signature enroll`: Pick a registered user to grant the signature handshake. After enrolling, the handshake string is displayed — paste it in the app for signature sign-in (`/server --signature show <name>` re-displays it).
- `/server --signature unenroll <name>`: Remove the handshake — required before the user can be deleted with `/server user rm <name>`.

#### Signature sign-in from the app
When Server Integrity Signature is chosen as the security measure: the app asks for the server `IP:port`, connects (server must be running — only you can start it), then the user signs in with the credentials of the enrolled user. The presented signature handshake is matched server-side; a match returns **200 OK** and the session token. Clear error messages are returned at each step (wrong server, no signature, not enrolled, bad credentials, signature mismatch).

### CLI Commands:
- `phantombox server start [--port 8443]`
- `phantombox server close`
- `phantombox server user <username> <password> [--privilege all|regular|use-only]`
- `phantombox server users`
- `phantombox server status`
- `phantombox server logs [--tail 50]`


## Subagents Architecture (/subagents)

PhantomBox supports configuring specialized subagents (local or cloud models) with custom nicknames, roles, and automated helper scripts:

### Subagent Commands:
- `/subagents` or `/subagents --help`: Show the subagents command guide.
- `/subagents setup <nickname> <model> [role]`: Register or update a subagent with a unique nickname and designated model.
- `/subagents scripts`: View available automated helper scripts (e.g. `suggestions`, `web_assistant`, `code_reviewer`, `terminal_operator`).
- `/subagents scripts <nickname> <script1,script2>`: Assign scripts to a subagent.
- `/subagents --list`: View all registered subagents.
- `/subagents rm <nickname>`: Remove a subagent.
- `/subagents --global auto <nickname>`: Automatically assign a subagent as a helper across all sessions.
- `/subagents auto <nickname>`: Attach a subagent to assist the current chat session.
- Models can autonomously delegate tasks, terminal executions, or file operations to subagents via the built-in `call_subagent(nickname, task)` tool.

## Identity & Core API Keys

- `/user --signin` - Sign in via terminal with PhantomBox Identity.
- `/user --color <color>` - Set your display-name color (e.g. `/user --color cyan`).
- `/logout` (or `/logout`) - Revoke the session server-side and clear stored credentials.
- `/api keys` - Manage Core API keys (`create`, `delete <id>`, `--help`); must be signed in.

## Chat Session Persistence (/chat)

- `/chat save [name]`: Save the current chat conversation into a persistent session file.
- `/chat restore`: Opens an interactive session dialog listing all saved chats. Pressing `Enter` restores the chosen session, and pressing `d` deletes the highlighted session from disk.
- Sessions launch with automatic restore; `phantombox --no-restore` skips it.

## Model Tools: Move & Delete Files
- **`move_file(source_path, destination_path)`**: Move or rename any file or directory inside `phantombox-dir`.
- **`delete_file(path)`**: Delete a file or directory inside `phantombox-dir`.


## PhantomBox Autonomous Smart Router (`phantombox/router`)

The Smart Router is PhantomBox's signature zero-friction intelligence engine. Instead of manually testing dozens of cloud models or providers to see which keys have quota or return a `200 OK`, users select `phantombox/router`:

### How It Works:
1. **Zero-Key Entry**: Listed under `/providers --connect` as the `PhantomBox Router` (requires no API key).
2. **Automated Ping & Fallback**:
   - Gathers all connected cloud providers (OpenRouter, Groq, Claude, OpenAI, Gemini, Qwen, DeepSeek, Mistral, etc.).
   - Dispatches requests across candidate models until a responsive `200 OK` model is found.
3. **Adaptive Learning Algorithm**:
   - Every time a model successfully returns a response, its provider, model ID, latency, and success count are cached.
   - When verified models exist in the cache, the router tries up to **10 exploratory calls** before immediately falling back to the assured working models.
   - If multiple verified models exist, calls are distributed to minimize response times.
4. **Attribution Imprint**:
   - Displays the winning model and latency below the response:
     `Response returned by: openrouter/deepseek/deepseek-chat via phantombox after 1.4s`
5. **Router Management (`/phantombox --router`)**:
   - `/phantombox --router`: View active router strategy, verified models, and latency benchmarks.
   - `/phantombox --router attempts <N>`: Adjust max exploratory attempts before guaranteed fallback.
   - `/phantombox --router timeout <seconds>`: Adjust per-model probe timeout (default: 6.0s).
   - `/phantombox --router clear`: Reset router latency and model history.


## PhantomBox Subagents Mode (`phantombox/subagents`)

In addition to `phantombox/router`, PhantomBox provides `phantombox/subagents` as a selectable model entry:
- **Router + Autonomous Helper Subagent**: Runs the autonomous Smart Router to find a responsive 200 OK model, while automatically provisioning and attaching a helper subagent (default: `subagent1` with `suggestions` script) using one of the verified 200 OK endpoints.
- **Provider Consistency**: The router locks onto the winning model for subsequent tool-call iterations within the turn, ensuring that tool calls and syntheses are executed by the exact same model unless an error occurs.
- **Persistent Streaming Spinner**: If a model experiences generation lag or latency between token chunks, an active `Generating…` spinner remains visible directly below the streaming message until completion.


## Smart Router Resiliency & Cloud Exhaustion Fallback

- **Local Model Auto-Fallback**: If all configured cloud providers fail or exhaust credits/quotas during routing, PhantomBox automatically falls back to any running local offline model (e.g. `qwen2.5-0.5b`) without dropping the user's prompt.
- **Actionable Diagnostic Prompt**: If no local model is currently running when cloud quotas are depleted, PhantomBox outputs an actionable system diagnostic advising the user how to spin up a local zero-cost model (`phantombox start <model>`) or pull a lightweight offline model (`phantombox pull qwen2.5-0.5b`).
- **Clean Imprint Styling**: The attribution footer (`Response returned by: ... via phantombox after Xs`) is rendered with bold cyan for the model name, orange for phantombox, and green for latency.


## Provider & Model Icons

Provider and model rows show a small colored icon rendered from the bundled PNGs (in `src/phantombox/providers/`):
- **`chafa.py` truecolor block art** when available (installed by default; pure wheels for Windows, macOS and Linux). The PNG pixels are fed directly to chafa via Pillow, so no ImageMagick is needed on Windows.
- **Half-block / emoji badge fallback** when chafa or Pillow is missing, so the UI never breaks.

## Tool Step Cards & Diff Panel

While the model works, each tool call renders as one compact step row instead of a raw output dump:
- **File steps** (`✚ Created`, `✎ Wrote`, `✎ Edited`, `✖ Deleted`) show a `▸` arrow. Clicking the row expands a short inline diff preview plus the change counters `+N −N` (green/red).
- **Command steps** (`⌘ Used Shell`) show only the command that ran, never its full output. Expand to see the working directory + command line.
- **Other tool steps** (`Read file`, `Used Shell`, …) show the step name and the argument it acted on (path, query, …). Result text is kept out of the chat on purpose — ask the model to summarise when you need details.
- **Diff panel**: clicking the `+N −N` counters opens a right-side overlay with the filename, the diff counts, green added lines, red removed lines and grey unchanged context. Close it with the small **✕** at the top right (or `Esc` / `q`).

## Session Deletion (Permanent)

- Deleting a session from the sessions panel is permanent: the session is removed from the database **and** registered in a `deleted_sessions` tombstone, so later autosaves can never resurrect it. This also fixes `phantombox/router` sessions, which previously reappeared because their autosave ran after the delete.
- Deleting the session you are currently in closes it and starts a fresh one.
- Tombstones are pruned automatically after 30 days.

## Context Windows (incl. NVIDIA 1M)

- The context meter reads the provider-reported context limit when available.
- **NVIDIA models default to a 1,000,000-token window** when the provider does not report one (covers `nvidia/…` and `nvidia:…` model IDs). Provider-reported limits always win over the fallback.

## Shared Memory (`memory` tool)

The model has a `memory` tool for short durable notes that survive across sessions (user preferences, prior decisions, project facts):
- `memory(action='add', content=…, category=…)`, `action='list'`, `action='delete', id=…`, `action='clear'`.
- Notes are capped at **700 characters** each, with a maximum of **120 notes** (oldest evicted first). The model is instructed to keep notes short and to never store secrets or API keys there.
- Ask in plain chat: *“remember that I prefer X”* or *“what do you remember about this project?”*.

## Project Rules File (`.phantombox/rules.md`)

- Every project directory a session works in automatically gets a `.phantombox/rules.md` file on first open (created by `ensure_rules_file`; existing files are never overwritten).
- The file is **read on every prompt** for that session and injected into the system prompt, so its instructions stay in force without repeating them in chat.
- Put stack, commands, conventions and hard “do not” rules there. Each directory has its own rules file, so two projects can carry different rules at the same time. Rules override shared-memory notes when they conflict.

## Per-Session Settings

- `/settings` changes **the current session only**, not the app-wide defaults: permission mode, read/write scope, custom auto-approve tools, internet search and thinking mode.
- Switching sessions restores that session's own settings; new sessions start from the global defaults.
- Session-scoped keys: `permission_mode`, `allowed_read_paths`, `allowed_write_paths`, `custom_auto_approve_tools`, `enable_internet_search`, `enable_thinking`.
- Permission modes: **Restricted** (ask before tool runs), **Custom** (auto-run only the tools you tick), **Full Access** (runs everything — use only in a disposable project).

## Usage Guide (`/help --usage`)

Type `/help --usage` in chat for a condensed, model-smart guide: choosing the right model, prompting for results, reading the tool step cards, sessions & project rules, per-session settings, shared memory, context hygiene and everyday commands. `/help` lists every slash command.

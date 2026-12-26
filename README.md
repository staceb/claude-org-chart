# Claude Code org chart

A small local dashboard for running a team of [Claude Code](https://claude.com/claude-code) sessions as if they were staff. Each session is a card on an org chart. You can see who's working, who's idle and who's waiting on you, read what each one last finished, and message any of them without opening its Terminal window.

![The org chart running a ten-agent marketing team](docs/screenshot.png)

It's one Python file (standard library only) and one HTML page. It runs on your Mac, on localhost.

## What it does

- **Live status for every agent.** It reads Claude Code's session registry (`~/.claude/sessions/`) and shows each session as Working, Running a command, Waiting on you, Idle or Offline, with one line on what it's doing right now.
- **"Finished" notices.** When an agent goes from working to idle, its card gets a FINISHED tag and a macOS notification. The card shows its last message under "Last job".
- **Needs-you alerts.** When an agent stops on a permission or choice prompt, you get a notification saying it needs you.
- **Message an agent from the page.** Click a card to open a panel with the agent's full last message and a text box. Your message is typed into that agent's session, prefixed with "[From <you>, via the org chart]". It refuses to type while the agent is on a prompt, so a message can never answer a permission question by accident.
- **Images in messages.** Drop or paste an image into any message box. It's saved in `uploads/` on your Mac, and its path goes into the message, so the agent can open it. PNG, JPG, GIF, WebP and HEIC up to 20 MB; anything else is refused.
- **Decision queue.** Agents can drop a JSON file into `decisions/` to ask you something. It shows under "Waiting on you" with buttons. Your answer is typed back into the agent's session.
- **Recent activity feed.** Finished jobs, needs-you alerts and your own messages, newest first. Clear entries one at a time with ×.
- **Open or reopen an agent.** "Open in Terminal" brings its window to the front, or resumes the session if it isn't running.

## Requirements

- macOS (notifications and Terminal control use AppleScript)
- Python 3.9+
- Claude Code, with each agent started as a **named** session (`claude -n <name>`), so the chart can match cards to sessions
- Terminal.app (typing into sessions targets Terminal tabs)

## Setup

```bash
git clone https://github.com/<you>/claude-org-chart.git
cd claude-org-chart
cp org.example.json org.json   # then edit it
python3 server.py              # http://localhost:7777
```

### org.json

One entry per person or agent:

| Field | Meaning |
|---|---|
| `id` | Short unique id |
| `title` | Shown on the card, e.g. "Head of Marketing" |
| `parent` | `id` of the card above it (`null` for the top) |
| `human` | `true` for you. Your `who` is used in message prefixes |
| `session` | The Claude Code session name (`claude -n <session>`) |
| `cwd` | The absolute folder the session runs in. Used to find its transcript and to reopen it |
| `brief` | Optional. A file the agent reads when the chart starts it fresh |
| `resume` | Optional. A Claude Code session id to resume when you open this agent, for bringing an existing conversation into the chart under its `session` name |

### Decision files

An agent asks you something by writing `decisions/<anything>.json`:

```json
{
  "from": "research",
  "title": "Run the extra searches tonight?",
  "detail": "About 20 minutes. Read-only.",
  "options": ["Yes", "Not tonight"],
  "status": "pending"
}
```

### Options (environment variables)

| Variable | Default | What it does |
|---|---|---|
| `ORG_PORT` | `7777` | Port |
| `ORG_TEAM` | `Agent Team` | Name in the header, and in the first message to a newly started agent |
| `ORG_RULES` | unset | Path to a shared rules file every new agent is told to read first |
| `ORG_TS_HOST`, `ORG_TS_USER` | unset | Optional phone access through `tailscale serve`. Only requests for that tailnet host, from that Tailscale login, are allowed. Leave both unset for localhost only |

To keep it running, use a LaunchAgent (`launchctl`) or any process manager.

## Safety notes

- It listens on `127.0.0.1` only. Requests must carry the right `Host`, and every write needs an `X-Org: 1` header, which blocks simple cross-site requests.
- Everything typed into Terminal goes through fixed AppleScript with the text passed as an argument, never spliced into the script.
- It only reads `~/.claude`. Agent transcripts can hold private material, so don't expose the port to a network you don't control.
- Messages you send become instructions to an agent. Treat the text box like typing into the session yourself.

## Files

- `server.py`: the server, file watcher and notifications
- `index.html`: the page
- `org.example.json`: a sample team
- `state.json`, `decisions/`, `uploads/`: created at runtime and ignored by git

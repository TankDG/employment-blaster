# Employment Blaster

A job search machine that runs on your own computer. You tell it who you are,
where you want to work and which roles you want. It then:

1. **Finds open roles** in public listings for every role and city you chose,
   and also takes any job link or company website you paste.
2. **Filters and scores** them: right city, right seniority, no jobs that
   require a language you do not speak.
3. **Builds a CV per company**, aimed at the role that matched.
4. **Finds the people to contact** at each company for that role (founders,
   the head of the team, recruiters) and works out their email address.
5. **Writes the outreach**, in your voice, and in the contact's language when
   you speak it (people in Germany get German if you speak German, and so on).
6. **Sends what you choose.** You tick the people in a table and press Send.
   The emails leave from your own Gmail with your signature and the CV for
   that company, at most 20 a day. Nothing goes out that you did not tick.
7. **Tracks every application**: who replied, what bounced, which company
   invited you to an interview or a case study, which one said no. Changes
   show up as notifications on the main page.

It works together with Claude or ChatGPT on your computer: the assistant sets
you up, writes the emails when you have no API key, and reads your email
threads to keep each application's status up to date. It never sends for you.

Everything stays on your machine. Your profile, CV and keys are never
committed to git.

## Install

You need Python 3.10 or newer (python.org) and Google Chrome.

1. Download this repository (Code, Download ZIP) and unzip it where you want
   the app to live, for example your Documents folder. Do not move it afterwards.
2. Run the installer once:
   - **Mac**: double-click `Install on Mac.command`. If macOS blocks it,
     right-click it and choose Open. If it says you do not have permission to
     run it, open Terminal, type `bash ` (with a space), drag the file into
     the window and press Enter.
   - **Windows**: double-click `Install on Windows.bat`.
3. It builds the environment, puts an **Employment Blaster** icon on your
   Desktop and starts the app. From then on, start it from the icon. Stop it
   with **Quit** in the app.

The first start creates a `workspace` folder inside the app folder:

| Folder | What is in it |
| --- | --- |
| `workspace/CVs/<Company>/` | The CV built for that company. One CV per company, aimed at the role that matched best |
| `workspace/contacts/` | Contact CSVs you export yourself from Clay or any other tool |
| `workspace/outreach.xlsx` | Jobs, companies and contacts with email, subject, text and LinkedIn note |
| `workspace/signature.html` | Your email signature, ready to paste into Gmail |

The app has buttons that open these folders.

Prefer a terminal? `python3 -m venv .venv && source .venv/bin/activate &&
pip install -r requirements.txt && python app.py`, then open http://127.0.0.1:8731.

## Set up

There are two ways. Both fill in the same file, `config/profile.yaml`.

### With Claude (recommended)

Claude interviews you and fills in everything: your details and signature,
cities, roles (picked from a menu, each with its department and the people
to contact), your CV content and the outreach templates in each language.
The Mac installer connects Claude Code by itself when it is installed.

- **Claude Code**: open a terminal in this folder, run `claude`, approve the
  `employment-blaster` connector when asked, and say **"set me up"**.
- **Claude Desktop**: Settings, Developer, Edit config, and add this (with
  your own path), then restart Claude and say **"set me up with Employment Blaster"**:

```json
{
  "mcpServers": {
    "employment-blaster": {
      "command": "/full/path/to/employment-blaster/.venv/bin/python",
      "args": ["/full/path/to/employment-blaster/mcp_server.py"]
    }
  }
}
```

Keep the app running while you talk to Claude.

### Connect ChatGPT

The same tools work in ChatGPT, through its desktop app or Codex. The
installer registers them automatically when the `codex` command is present.
By hand: in the ChatGPT desktop app open Settings, MCP servers, Add server,
choose STDIO, and enter the command
`/full/path/to/employment-blaster/.venv/bin/python /full/path/to/employment-blaster/mcp_server.py`.
Or in a terminal: `codex mcp add employment-blaster -- <that command>`.

Then open this folder as a project and say **"set me up"**. ChatGPT reads
`AGENTS.md`, which gives it the same instructions Claude gets. ChatGPT on
the web cannot reach a program on your computer, so use the desktop app.

### By hand

Open http://127.0.0.1:8731/setup and fill in the form: you, your CV, your
email signature (picture, role line, links), up to 5 cities, up to 5 roles
picked from a menu, experience level, languages and how your outreach should
sound. Each role brings its department, its job titles and the people to
contact, taken from `config/role_catalog.yaml`. For the CV content, copy `config/cv_blocks.example.yaml` to
`config/cv_blocks.yaml` and replace the made-up person with yourself.

## Keys

Clay is required. The others are optional, and the app tells you what each
missing one switches off.
Type them in the **Keys** section of the setup page, or paste them to Claude
during setup and it saves them for you. Either way they end up in `.env` in
this folder and only ever travel to their own service. The setup page is the
more private route, because a pasted key stays in your chat history.

| Key | What you get | Where |
| --- | --- | --- |
| `CLAY_API_KEY` | **Required.** The people to contact at each company. Without it there is nobody to write to | app.clay.com (the free plan is enough to start), Settings, API keys |
| `ANTHROPIC_API_KEY` | The app writes the personal emails by itself (Sonnet is fine). Without it, Claude writes them when you say "write my outreach" | console.anthropic.com, API keys. Pay as you go, about one cent per email |
| `GMAIL_ADDRESS` / `GMAIL_APP_PASSWORD` | Sending the emails you tick (20 a day at most) or saving them as drafts, with CV and signature; labels `Jobs/Company`; reply and bounce tracking; rejected companies moved to `Jobs Rejected/Company` | An app password from myaccount.google.com/apppasswords (needs 2-Step Verification). Not your normal password |
| `SMARTPROXY_USER` / `SMARTPROXY_PASS` | Fewer LinkedIn rate limits when reading many postings | Any rotating residential proxy. Set its host in `config/settings.yaml` under `proxy.host` |

## Chrome extension (email formats)

The app learns each company's email format (for example `first.last@`)
through RocketReach's public pages, read by a small extension in your own Chrome.

1. Chrome, `chrome://extensions`, turn on Developer mode.
2. Load unpacked, pick the `chrome_extension` folder.
3. Log in to a free RocketReach account in that Chrome.

Lookups open as background tabs that close by themselves, so you can keep
using your computer while the app works. If a site asks for a human check,
that one tab stays open and the app tells you under Notifications.

## Use

The main page is a dashboard:

- **Notifications**: what changed since you last looked. New replies, emails
  that went out, bounces, new companies found, and emails that read like a
  rejection, an interview invitation or a case study. For those, one click
  confirms and updates the application.
- **Applications**: every company with its role and its stage: Found,
  Applied, Contacted, Replied, Interview, Business case, Final round, Offer,
  Rejected. Change a stage from the menu. Add your own stages in
  `config/settings.yaml` under `stages`.
- **Find jobs for my profile** (top right): finds new companies hiring for
  your roles in your cities, and checks the companies you already have for
  new roles. Run it as often as you like.
- **Paste links**: job postings (LinkedIn, Greenhouse, Lever, Ashby and
  others) or company websites. Jobs you paste are always kept.
- **Outreach**: the table of everyone you could write to. Click a row to
  read or change the email. Tick the people you choose and press **Send
  selected**: the emails go out from your own Gmail with your signature and
  the CV for that company. The app sends **at most 20 a day** (change
  `outreach.daily_limit` in `config/settings.yaml`); the rest wait for
  tomorrow. "Make Gmail drafts" puts them in your Drafts instead. Nothing is
  ever sent that you did not tick.
- **Gmail**: "Check" finds what was sent, who replied and what bounced.
  Everything is filed under the label `Jobs/Company`. Marking a company as
  rejected stops outreach to it and moves its mail to `Jobs Rejected/Company`.
- **Your files**: buttons that open the CVs, contacts and workspace folders.
- **Logs** shows every step in detail.

### What happens when the app starts

1. It opens Claude on your computer (change to `chatgpt` or `none` in
   `config/settings.yaml`, under `assistant`).
2. If Gmail is connected, it checks your mailbox and lists what changed
   under Notifications. This needs no AI.
3. If the Claude Code command line tool is installed, Claude also reads the
   email threads in the background and updates each application's stage
   (the `check-job-status` skill). With `open_on_start: chatgpt` and the
   Codex command line tool installed, ChatGPT's agent does the same.

### Skills for Claude and ChatGPT

In `.claude/skills/`. Claude Code picks them up by itself, and ChatGPT is
pointed to the same files by `AGENTS.md`:

| Say | Skill | What it does |
| --- | --- | --- |
| "set me up" | `setup-employment-blaster` | The interview that fills in your profile |
| "write my outreach" | `write-outreach` | Writes the personal emails when no API key is set |
| "check my applications" | `check-job-status` | Reads the threads, updates stages, leaves notifications |

## How it adapts to you

`config/profile.yaml` is the only personal file. The other files in `config/`
are generic, and your profile is laid on top of them when the app loads:

| In your profile | Becomes |
| --- | --- |
| cities, remote | the location rules |
| roles | job title matching, the CV variant, and the people to contact |
| experience | the seniority rules |
| languages | which postings are dropped, and the language of each message |
| outreach | the writer's facts, voice, rules, templates and translations |

## Status

This is a first public version. What has and has not been tried:

| Part | State |
| --- | --- |
| Setup page, role menu, signature, dashboard, stages, notifications, filters, scoring, CV per company, language aware templates | Checked with example data |
| Outreach sending, Gmail drafts, labels, reply and bounce tracking, rejected labels | Checked against a simulated mailbox only, not yet against a real Gmail account. If a step fails it says why and changes nothing |
| **Find jobs for my profile** (LinkedIn public search) | Not yet run against LinkedIn. It can be rate limited without a proxy. If it returns little, paste links |
| Chrome extension background tabs | Not yet run in a real Chrome |
| Installers (Mac and Windows), start-up check by Claude or ChatGPT | Written, not yet run on a real machine |

If something breaks, the **Logs** page shows the step and the reason.

## Privacy

`.env`, `config/profile.yaml`, `config/cv_blocks.yaml`, your signature picture
and `workspace/` are in `.gitignore`. Check `git status` before you push a fork.

The app has no password and answers only on your own computer (`127.0.0.1`).
It refuses requests that come from other websites.

## License

MIT. See `LICENSE`.

# Rocket.Chat Exporter

Export messages, files and chat history from Rocket.Chat via a web interface.

## Quick Start

Run the setup script:

```bash
# macOS / Linux
chmod +x setup.sh
./setup.sh

# Windows (PowerShell or cmd)
setup.bat
```

The script will check dependencies, set up the environment and launch the app.
Once running, open **http://localhost:8000** in your browser.

## Manual Setup

### Docker (recommended)

```bash
docker build -t rocketchat-exporter .
docker run -p 8000:8000 -v "$(pwd)/exports:/app/exports" rocketchat-exporter
```

Or with docker-compose:

```bash
docker-compose up
```

### Local (Python 3.11+)

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
uvicorn webapp.main:app --reload
```

Open **http://localhost:8000**.

## How to Use

### 1. Get Rocket.Chat Tokens

1. Open Rocket.Chat in your browser
2. Click on your avatar (top left corner)
3. **My Account** → **Personal Access Tokens**
4. Enter a token name (any) → click **Add**
5. Copy **User ID** and **Token** (shown only once!)

> **Important:** The token grants access to all your messages. Do not share it with third parties.

### 2. Enter Credentials in the Web UI

In your browser at http://localhost:8000 fill in three fields:
- **Rocket.Chat Server** — with or without `https://` (e.g. `your-server.rocket.chat`)
- **User ID** — from the step above
- **Auth Token** — from the step above

### 3. Select Chats and Export

1. Click **Scan Rooms**
2. Rooms are grouped by type: direct messages, public, private
3. Select the chats you need using checkboxes
4. Click **Export Selected**
5. Wait for completion and download the archive

If a room is too large — click **Skip**. It can be resumed later via the skipped rooms section.

### Auto-load Tokens (optional)

To avoid entering tokens every time, create a `.tokens` file in the project root:

```
BASE_URL=https://your-server.rocket.chat
USER_ID=your_user_id
AUTH_TOKEN=your_auth_token
```

Fields in the web UI will be pre-filled automatically.

## CLI Mode

Export can be run without the web interface:

```bash
# Create .tokens (see above)
python3 export.py
```

## Export Structure

```
exports/
  chats/
    export_room_timestamp/
      export_room_timestamp.json   # Data in JSON
      export_room_timestamp.html   # HTML viewer
      files/                       # Attachments and files
      avatars/                     # User avatars
      emoji/                       # Custom emoji
  index.html                       # Search across exports
```

## API

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/health` | Health check |
| `GET` | `/api/load-tokens` | Load tokens from .tokens |
| `POST` | `/api/rooms` | List rooms |
| `POST` | `/api/export` | Start export |
| `GET` | `/api/jobs/{id}` | Job status |
| `POST` | `/api/jobs/{id}/skip` | Skip current room |
| `DELETE` | `/api/jobs/{id}` | Cancel job |
| `GET` | `/api/jobs/{id}/download` | Download archive |
| `GET` | `/api/skipped` | Skipped rooms |
| `POST` | `/api/resume-skipped` | Resume skipped |
| `GET` | `/api/downloads/exports` | Download all exports as zip |
| `DELETE` | `/api/exports/{name}` | Delete export |

## Project Structure

```
webapp/
  main.py              # FastAPI app, routes and API
  export_service.py    # Export job management service
  i18n/                # Translation files (en, ru)
  templates/
    index.html         # Web interface
export.py              # Export core (Rocket.Chat API)
convert.py             # Message to HTML converter
setup.sh               # Setup and launch script
Dockerfile             # Docker image
docker-compose.yml     # Compose launch
requirements.txt       # Python dependencies
```

## Requirements

- **Docker** ([download](https://docs.docker.com/desktop/)) (recommended) or **Python 3.11+** ([download](https://www.python.org/downloads/))
- Rocket.Chat with API enabled
- Personal Access Token

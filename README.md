# 2600 – *Off The Hook* Transcript Editor
## README — v3.19

A terminal-based editor for WhisperAI-generated HTML transcripts. 

It is designed for editing speaker IDs, dialogue text, timestamps, highlights, 
and speaker colors while keeping the transcript's existing HTML structure intact.

The editor uses Python's `curses` interface and is intended for a Linux terminal. 
It has been used with GNOME Terminal.

---

## Features

- Edit speaker IDs and their foreground/background HTML colors.
- Maintain a speaker configuration file (`my_speakers.conf` or `speakers.conf`).
- Keep a session list of recently used speaker IDs, with quick keys `9` through `0`.
- Edit transcript dialogue in a pop-up editor with live Aspell spell checking.
- Request spelling suggestions and add words to a personal dictionary.
- Split transcript lines and assign a speaker to the new line.
- Insert or delete transcript lines.
- Highlight selected text and create anchors.
- Automatically renumber `<a name="...">` anchors when saving.
- Undo supported editing operations.
- Synchronize transcript navigation with linked MP3 audio using `mpv` or VLC.
- Follow audio playback as it moves through the transcript.
- Search transcript text and speaker IDs.
- Choose among transcript wrapping modes and background display modes.
- Move the text-edit pop-up with the keyboard.
- Retro ANSI-style startup screen.

## Requirements

- Linux or another Unix-like environment with a working terminal.
- Python 3.10 or newer is recommended. The current development environment has also been used with Python 3.14.
- A terminal with `curses` support.
- `mpv` or VLC (`vlc`/`cvlc`) for audio playback.
- Aspell for spell checking and spelling suggestions.

Audio playback and spell checking are optional. The editor can still be used without either, but their related 
features will not be available.

### Debian / Ubuntu packages

A typical installation is:

```bash
sudo apt install python3 aspell mpv
```

If you prefer VLC, install it instead of or in addition to `mpv`:

```bash
sudo apt install vlc
```

---

## Starting the editor

Make the script executable if necessary:

```bash
chmod +x speaker_editor.py
```

Run it with the path to an HTML transcript:

```bash
./speaker_editor.py YYYY-MM-DD.htm
```

Or:

```bash
python3 speaker_editor.py YYYY-MM-DD.htm
```

For best results, use a reasonably large terminal. The editor's default target width is 205 columns. 
It can ask the terminal to widen itself at startup.

### Command-line options

```text
usage: speaker_editor.py       [-h] [-c CONFIG] [--dict DICT]
                               [--mp3-dir MP3_DIR] [--audio AUDIO]
                               [--player {auto,mpv,vlc}] [--play]
                               [--no-spell] [--no-splash] [--no-backup]
                               [-W] [--no-widen] [--width WIDTH]
                               [--html-bg | --black-bg]
                               html_file
```

| Option | Description |
|---|---|
| `html_file` | HTML transcript to edit (required). |
| `-c`, `--config PATH` | Use a specific speaker configuration file. |
| `--dict PATH` | Use a custom personal spelling dictionary. |
| `--mp3-dir DIR` | Directory containing local MP3 files. |
| `--audio FILE` | Explicit audio file; overrides MP3 directory lookup. |
| `--player auto\|mpv\|vlc` | Select the audio player. `auto` prefers mpv, then VLC. |
| `--play` | Start audio playback automatically. |
| `--no-spell` | Start with spell checking disabled. |
| `--no-splash` | Skip the retro startup screen. |
| `--no-backup` | Do not create a `.bak` backup on first save. |
| `-W`, `--widen` | Automatically request terminal widening without prompting. |
| `--no-widen` | Do not prompt to widen the terminal. |
| `--width N` | Target terminal width when widening (default: 205). |
| `--html-bg` | Use the HTML file's background color without prompting. |
| `--black-bg` | Use a black/default terminal background without prompting. |

Examples:

```bash
# Open a transcript and skip the splash screen
./speaker_editor.py YYYY-MM-DD.htm --no-splash

# Use a specific speaker list and MP3 directory
./speaker_editor.py YYYY-MM-DD.htm \
    --config ./my_speakers.conf \
    --mp3-dir /path/to/mp3

# Select VLC, start playback, and do not prompt to resize
./speaker_editor.py YYYY-MM-DD.htm \
    --player vlc --play --no-widen

# Use a narrower target terminal width
./speaker_editor.py YYYY-MM-DD.htm --width 160
```

---

## Keyboard reference

The on-screen help is available at any time with **F1** or **?**. 
Some keys are context-sensitive; keys listed under the pop-up editor apply only while that pop-up is open.

### Audio playback and timestamp synchronization

| Key | Action |
|---|---|
| `Enter` | Play or seek audio to the highlighted line's timestamp. |
| `P` or `F2` | Pause or resume playback. |
| `f` or `F3` | Toggle Follow-Audio; the cursor follows playback. |
| `,` / `.` | Seek backward / forward by 5 seconds. |
| `F4` or `x` | Open playback-speed menu (0.5×–3× or custom). |
| `F5` | Stop the audio player. |

### Navigation, view, and search

| Key | Action |
|---|---|
| `↑` / `↓` or `k` / `j` | Move one transcript line up or down. |
| `PgUp` / `PgDn` | Move one screen page. |
| `Home` / `End` | Jump to the first or last transcript line. |
| `w` | Cycle `<pre>` wrapping modes: ALIGN, PRE, NONE. |
| `←` / `→` | Scroll horizontally when wrapping is NONE. |
| `b` | Toggle HTML background color versus black/default background. |
| `/` | Search transcript text or speaker IDs. |
| `n` | Go to the next search match. |

### Speaker IDs and colors

| Key | Action |
|---|---|
| `1`–`9`, `0` | Assign or insert one of the ten most recently used speaker IDs. | 
|              | The quick-key slots retain their order for the current session. |
| `Space` or `p` | Open the speaker pop-up menu to assign or insert an ID. |
| `#` | Assign/insert a speaker using its configuration code (for example, `000` or `042`). |
| `i` | Create a new speaker ID with optional foreground/background HTML colors. |
| `r` | Repeat the last assigned speaker ID and colors. |
| `y` | Copy the highlighted line's speaker ID and colors for temporary session use. |
| `Y` | Apply the temporarily copied speaker ID and colors to the highlighted line. |
| `g` | Toggle update scope: current line only versus all matching IDs. |
| `a` | Toggle Auto-Advance after assigning a speaker. |

### Transcript editing, highlighting, and spell checking

| Key | Action |
|---|---|
| `Tab` | Edit the dialogue text to the right of the speaker colon. |
| `Ctrl+B` or `F6` | In the Tab editor, split the line at the cursor and choose a speaker for the new line. |
| `o` or `Insert` | Insert a line below, copying the nearest timestamp and speaker. |
| `O` | Insert a line above. |
| `h` | Highlight text. Use arrow keys to select; `w`/`b` select by word; `Space` sets an anchor; `Enter` accepts; `c` clears. |
| `d` or `Delete` | Delete the line and renumber anchors. The operation can be undone. |
| `v` or `F7` | Toggle spell checking on/off. Spelling errors are shown in the transcript. |
| `m` | Show Aspell suggestions for the current line. |
| `+` or `=` | Add a word from the current line, or a custom word, to the personal dictionary. |
| `]` / `[` | Jump to the next / previous line containing a spelling error. |

### File and session controls

| Key | Action |
|---|---|
| `u` | Undo the last supported edit (speaker assignment, insert, split, highlight, text edit, or delete). |
| `c` | Reload the speaker configuration file. |
| `s` | Save the transcript, renumber anchors, and remember the current cursor line. |
| `F1` or `?` | Show the built-in keyboard help. |
| `q` | Quit. If changes are pending, the editor asks for confirmation. |

---

## Editing text and moving the pop-up

Press **Tab** on a transcript line to edit the dialogue portion of that line. The editor opens a pop-up window.

- Completed words are checked as you type when Aspell is available.
- The word currently being typed is not flagged until you finish it (for example, by typing a space).
- Misspellings are highlighted.
- **Ctrl+G** opens suggestions for a spelling error.
- **Enter** saves the edit; **Esc** cancels it.
- **Ctrl+B** or **F6** splits the line at the cursor when line splitting is available.

### Moving the text editor window

The pop-up can be repositioned without using the mouse:

1. Press **F8** to enter window-movement mode.
2. Use the **arrow keys** to move the pop-up.
3. Press **F8** again to finish moving and return to text editing.

The window is kept within the terminal boundaries. This keyboard method is the recommended way to move the pop-up in terminals such as GNOME Terminal.

---

## Speaker configuration

The editor looks for a speaker configuration file in this order:

1. A file explicitly supplied with `--config`.
2. `my_speakers.conf` in the current working directory.
3. `speakers.conf` in the current working directory.
4. `~/.config/speaker_editor.conf`.

If no configuration file exists at the default location, the editor creates one with starter entries.

The configuration file stores speaker codes, speaker IDs, optional foreground/background colors, and optional comments. 
Existing `my_speakers.conf` files can be used by placing them in the working directory or passing their path with `--config`.

The editor also maintains a session-only recent-speaker list for quick assignment. 
The `1`–`0` quick-key positions are stable during that session; selecting an already listed speaker does not reshuffle the slots.

---

## Personal spelling dictionary

The default personal dictionary is:

```text
~/.config/speaker_editor_dict.txt
```

Use `--dict PATH` to select another file. 
Words added through the editor are stored in this personal dictionary so Aspell can recognize them in later sessions.

To use the spell-checking features, make sure `aspell` is installed and available in your shell's `PATH`.

---

## Audio files

The editor reads audio links and timestamps from the transcript HTML. 
It can locate local MP3 files in the configured MP3 directory, or you can provide an explicit audio file with `--audio`.

The default audio directory configured in the script is:

```text
/mnt1/Off-The-Hook-Audio-Archive/mp3
```

The audio player backend defaults to `auto`, which tries `mpv` first and then VLC. Use `--player mpv` or `--player vlc` to select one 
explicitly.

If audio playback is unavailable, verify that the audio file exists, that the selected player is installed, and that the player can be 
launched from the terminal.

---

## Saving and backups

- Use `s` to save.
- Unless `--no-backup` is specified, the editor creates a `.bak` backup on the first save of the session.
- Saving renumbers the transcript's `<a name="...">` anchors.
- The editor remembers the last cursor line for the next session.
- Use `q` to quit. If there are unsaved changes, the editor prompts before exiting.

**Keep an original copy of important transcripts.** 

Although the editor is designed to preserve existing HTML markup, a separate backup is always a good idea before bulk editing or testing.

---

## Terminal notes and troubleshooting

- Use a real interactive terminal; `curses` requires a TTY.
- A wide terminal is recommended. The default resize target is 205 columns; use `--no-widen` if your terminal does not support the resize 
  request.
- If function keys are intercepted by the desktop environment or terminal, check GNOME Terminal's keyboard shortcuts.
- If the display becomes garbled, try resizing the terminal or restarting the editor.
- For audio problems, check that `mpv` or VLC is installed and that the transcript's audio link points to the expected file.
- For spell-checking problems, check `aspell` with `command -v aspell`.

---


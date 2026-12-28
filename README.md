# wmu (Wake Me Up)

wmu plays a chime when your AI agent needs your attention or is done replying, or a long terminal command finishes, and you have stepped away (or slept away). It stays quiet while you are moving the pointer, scrolling, or typing.

## Setup

```bash
git clone https://github.com/mahreenaisha/wmu.git
cd wmu
python3 scripts/setup.py
```

Press Enter to install what it finds on this machine (Cursor, WSL, and Windows Terminal). Restart Cursor and open a new terminal tab once. After that, new tabs pick the hook up on their own.

## Commands

```bash
wmu off
wmu on
wmu chime
```

`wmu off` stops the chimes until you run `wmu on`.

`wmu chime` picks the sound for each activity. `all` uses one sound for every activity.

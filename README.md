# wmu (Wake Me Up)

wmu plays a chime when your IDE or terminal needs you, so you can do something else while it works. It stays quiet while you are moving the pointer, scrolling, or typing.

The chime waits 10 seconds, then plays only if you are still idle. It does that when:

- an AI reply is finished
- a command is finished, or it fails
- a command is sitting at a prompt waiting for you
- Cursor is about to run a shell command or an MCP tool and is still waiting

That last one is the approve or deny card. Cursor only shows the card when its run mode asks first, such as Allowlist or Ask. If every command runs on its own, there is no card to wait on, and this chime has nothing to catch. A command that is actually running can also reach the same 10 seconds, because Cursor does not say whether it is waiting for you or just busy.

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

`wmu chime` plays the sounds and lets you pick one for each activity: a finished reply, something that needs you, a finished command, and a failed command. Type `all` to use the sound you just heard for every activity.

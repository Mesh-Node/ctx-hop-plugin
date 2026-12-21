---
name: setup
description: "Use when Local Attention Layer is installed, enabled or updated, or the user asks to turn it on, check it or undo it. Selects it as the context engine with the user's consent, then verifies."
---

# Set up Local Attention Layer

Enabling the plugin does not start it. It runs only when it is the profile's context engine. Selecting it is
two settings: `context.engine` and `compression.enabled`. Work on the current profile only.

## 1. Read the current state

```bash
hermes config path
hermes config get context.engine
hermes config get compression.enabled
hermes config get plugins.entries.local-attention-layer.settings.mode
hermes plugins list --plain --no-bundled
```

Check that the path is the profile the user means. "Config key not set" for the mode is normal: it means active.
Keep the first two values. They are what undo restores.

If the engine is already `local-attention-layer` and compression is `false`, change nothing and go to step 4.

## 2. Get consent

- **The user already asked you to select, switch to or turn on this engine:** that is consent. Go to step 3.
- **Anything else** (they only installed, enabled or updated the plugin, or asked what it does): ask, and wait for
  the answer. If you cannot ask in this session, stop here and report the question. Do not make the change.

Ask with the real values from step 1:

> Local Attention Layer is installed but not running. Make it the context engine for profile **NAME**?
> - `context.engine`: OLD -> `local-attention-layer`
> - `compression.enabled`: OLD -> `false`
>
> It runs active: once a chat passes 80% of the model's window, each request carries the newest messages and a short
> header instead of the whole chat. The full transcript stays on disk. You can undo it at any time.

Offer three answers: **Yes, active**; **Yes, but dry run first** (logs what it would do and changes no request);
**No**. If a mode is already saved, say which one and keep it unless the user picks another.

## 3. Make the change

```bash
hermes plugins enable local-attention-layer --no-allow-tool-override
hermes config set context.engine local-attention-layer
hermes config set compression.enabled false
```

Only if the user chose dry run:

```bash
hermes config set plugins.entries.local-attention-layer.settings.mode dry_run
```

Use these commands. Do not edit `config.yaml` by hand, and do not change other profiles.

## 4. Verify

1. Run the `config get` commands from step 1 again and compare them with what the user agreed to.
2. The chat you are in keeps the engine it started with. Ask the user to start a **new chat**, send one message, and
   run `/slide status`. It should name this plugin and `mode=active` (or `mode=dry_run` if they chose that).
3. If `/slide` is unknown or the new chat shows nothing, the gateway needs a restart. That interrupts running chats,
   so ask the user before you restart it.
4. In the Desktop app, ask the user to confirm that they see the **Slide Window** tab in the side panel. It opens by
   itself once, the first time the app loads this version. If it is missing, use **Rescan** on the Plugins page, or
   open it with Ctrl+Alt+L (Cmd+Option+L on a Mac).

Report the old and new values, and say which of these checks you saw pass and which the user still has to confirm.
Do not say it is working on the settings alone.

## Undo

Put back the two values from step 1. On a profile that used Hermes's defaults, that is:

```bash
hermes config set context.engine compressor
hermes config set compression.enabled true
```

New chats then use Hermes's own compression again. The plugin can stay enabled.

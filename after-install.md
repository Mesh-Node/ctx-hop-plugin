# Local Attention Layer is installed, but not running yet

It starts when it is the profile's **context engine**. Enabling the plugin does not select it.

**If you are an agent:** do not select it on your own. If the user has already asked for it, go ahead. Otherwise show
them the two settings below with their current values, and ask first. Once the plugin is enabled, load the skill
`local-attention-layer:setup` for the full steps, the checks and the undo.

**To select it yourself:**

```bash
hermes plugins enable local-attention-layer
hermes config set context.engine local-attention-layer
hermes config set compression.enabled false
```

It then runs **active**. To watch first with every request unchanged, also run:

```bash
hermes config set plugins.entries.local-attention-layer.settings.mode dry_run
```

**Check it:** start a new chat, send a message, and run `/slide status`. In the Desktop app the Slide Window opens in
the side panel once.

**Undo:** set `context.engine` and `compression.enabled` back to what they were (`compressor` and `true` by default).

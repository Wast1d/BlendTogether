# Development

Use a stock Blender 4.2+ executable with its bundled Python and NumPy. Standalone relay, tests and build discovery use Python 3.11+. Run commands from the repository root. Replace the executable name with an absolute path as needed.

## Build the extension

```sh
blender -b --factory-startup --offline-mode --command extension validate blend_together
blender -b --factory-startup --offline-mode --command extension build --source-dir blend_together --output-dir .
blender -b --factory-startup --offline-mode --command extension validate blend_together-0.1.0.zip
```

The archive is the installable artifact. GitHub source archives include the full project and have a different layout.

## Headless checks

```sh
python -m unittest discover -s tests -p "test_*.py"
blender -b --factory-startup --online-mode --python-exit-code 1 --python tests/blender_mesh.py
blender -b --factory-startup --online-mode --python-exit-code 1 --python tests/blender_shaders.py
blender -b --factory-startup --online-mode --python-exit-code 1 --python tests/blender_scene.py
python tests/duet.py blender
```

The duet uses loopback, two separate Blender processes with factory data and a supervised relay. It queues changes against the same revision, verifies that two edits within one position block and two edits to a single BSDF both survive, then checks object creation, parenting, renaming and unlinking. It changes coordinates through Blender's API in Sculpt Mode. Mouse input, perceived latency, GPU shading, interaction with unrelated add-ons and real WAN connections require separate evaluation.

The workflow checks Blender's official release directories for the highest stable patch of each series on Linux x64 and verifies the archive SHA-256 before extraction. Run `python scripts/fetch_blender.py --matrix` to see the current list. Keep the extension manifest open-ended and add feature guards and tests as Blender APIs evolve. A failing matrix job requires investigation before claiming support.

## Standalone relay

Automatic hosting uses Blender's bundled Python. A separate machine can run the exact same relay with Python 3.11+. Generate a fresh token and distribute it privately. Use a protected terminal when printing it.

```sh
export BLEND_TOGETHER_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(24))')"
printf '%s\n' "$BLEND_TOGETHER_TOKEN"
python blend_together/relay.py --bind 127.0.0.1 --port 9045
```

In PowerShell use the following commands.

```powershell
$env:BLEND_TOGETHER_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(24))"
Write-Output $env:BLEND_TOGETHER_TOKEN
python blend_together/relay.py --bind 127.0.0.1 --port 9045
```

Set the bind IP to your private VPN interface for a remote team. Choose **Join room** on every client, including the first one. The first client seeds the room. Wait for revision 1 before inviting anyone else. Stop the relay to discard its in-memory state.

## Code map

- `relay.py` handles admission, membership and ordered transactions. The first peer pins the Blender major.minor. A 4-byte big-endian size precedes each UTF-8 JSON frame.
- `wire.py` polls non-blocking sockets on Blender's timer. `session.py` owns the connection, optional child relay, sampling, edit deferral and presence.
- `sync.py` separates the accepted and locally desired states. A stale patch is rejected and retried after three-way reconciliation. No network thread touches Blender data.
- `scene.py` maps scene data and references. `mesh.py` validates topology and packed arrays. `shaders.py` maps built-in node types and selected RNA properties. `ui.py` registers the sidebar and lifecycle hooks.

Please include Blender version, operating system, exact steps and a minimal disposable project when reporting issues. Remove tokens and private assets first.

# Development

Use a stock Blender 4.2+ executable with its bundled Python and NumPy. Standalone relay, tests and build discovery use Python 3.11+. Run commands from the repository root. Replace the executable name with an absolute path as needed.

## Build the extension

```sh
blender -b --factory-startup --offline-mode --command extension validate blend_together
blender -b --factory-startup --offline-mode --command extension build --source-dir blend_together --output-dir .
blender -b --factory-startup --offline-mode --command extension validate blend_together-0.8.6.zip
```

The archive is the installable artifact. GitHub source archives include the full project and have a different layout.

## Headless checks

```sh
python -m unittest discover -s tests -p "test_*.py"
blender -b --factory-startup --online-mode --python-exit-code 1 --python tests/blender_mesh.py
blender -b --factory-startup --online-mode --python-exit-code 1 --python tests/blender_shaders.py
blender -b --factory-startup --online-mode --python-exit-code 1 --python tests/blender_scene.py
python tests/duet.py blender
python tests/duet.py blender blender_advanced.py
python tests/duet.py blender blender_surface_peer.py
python tests/duet.py blender blender_motion_peer.py
python tests/duet.py blender blender_modeling_peer.py
python tests/duet.py blender blender_presence_peer.py
python tests/duet.py blender blender_ink_peer.py
python tests/duet.py blender blender_shared_peer.py
python tests/duet.py blender blender_pipeline_peer.py
python tests/duet.py blender blender_conflict_peer.py
python tests/duet.py blender blender_dense_peer.py
python tests/duet.py blender blender_protected_peer.py
python tests/duet.py blender blender_resume_peer.py
python tests/duet.py blender blender_topology_peer.py
python tests/duet.py blender blender_dense_topology_peer.py
python tests/duet.py blender blender_compositor_peer.py
python tests/ensemble.py blender
```

Also run the same headless command for blender_animation.py, blender_rig.py, blender_tools.py, blender_textures.py, blender_sculpt.py, blender_brush.py, blender_lattice.py, blender_modifiers.py, blender_curves.py, blender_editmesh.py, blender_editkeys.py, blender_editweights.py, blender_editmultires.py, blender_editstructure.py, blender_gridstructure.py, blender_topobundle.py, blender_compositor.py, blender_room_size.py, blender_topomerge.py, blender_mesh_speed.py, blender_mesh_wire.py, blender_updates.py, blender_views.py, blender_cursor.py, blender_collaboration.py, blender_shapes.py, blender_nodegroups.py, blender_physics.py and the appropriate drawing test (blender_legacy.py on 4.2 or blender_pencil.py on 4.3+). The brush script uses native operator replay on Blender 4.4 and later. Older versions run native Dyntopo flood fill and Multires reshape without stroke replay. OpenSSL is needed for network hosting and TLS tests.

The dense topology duet extrudes opposite faces on a 101,124-vertex grid with shape keys and a vertex group. The two artists also change slider limits, influence, value and group locking. The first client adds a sculpt mask on one end while the second marks the four edges on the other end as seams. Set `BT_DENSE_MAX=1` for 249,001 starting vertices or `BT_DENSE_GRIDS=1` for one level of displaced Multires. These options require extra memory and time. The test compares data in Edit Mode and again after returning to Object Mode.

To time the local merge and its application separately, run the following command at the repository root. Omit `--multires` for the same cage without grids. The first argument after `--` is the source checkout, so the benchmark can also run against a previous version. The 225 subdivisions create 51,076 starting vertices.

```sh
blender -b --factory-startup --offline-mode --python-exit-code 1 --python tests/bench_topology.py -- . 225 --multires
blender -b --factory-startup --offline-mode --python-exit-code 1 --python tests/blender_gridstructure.py -- --dense
```

Use `--repeat` to check six identical merge results, report the median after a warm-up and count native displacement reshapes. Grid reconstruction first reuses unmodified corners. It must compare the complete predicted surface with the donor, including a changed reference frame. On mismatch Blender reshapes the private surface and rechecks the untouched corners. The benchmark excludes network and viewport time.

```sh
blender -b -t 4 --factory-startup --offline-mode --python-exit-code 1 --python tests/bench_topology.py -- . 225 --multires --repeat
```

Use `--levels --multires` to alternate between viewport levels 0 and 1 while the cage stays in Edit Mode. The script times application through the scene adapter, discards one warm-up, then reports seven measurements. A full grid readback after each sample runs outside the timer.

```sh
blender -b -t 4 --factory-startup --offline-mode --python-exit-code 1 --python tests/bench_topology.py -- . 225 --levels --multires
```

Add `--capture` to the topology benchmark to time a dirty sample of a single extrusion. It performs one warm-up and five timed reads of the same native edit cage, comparing geometry, weights and optional displacement against a full scene scan. Use the same Blender build, thread count and test script for both checkouts. The optional fourth argument after the separator enables Multires.

```sh
blender -b -t 4 --factory-startup --offline-mode --python-exit-code 1 --python tests/bench_topology.py -- . 225 --capture --multires
```

Each duet uses loopback, two separate Blender processes with factory data and a supervised relay. The first queues changes against the same revision and tests merging, creation, parenting, renaming and unlinking. The advanced scenario exchanges a posed and skinned armature, keyframes and painted textures over TLS. An attachment on the new rig also checks bone parenting, motion and detachment. The surface scenario creates two masks and distinct face sets concurrently, combines clearing with new paint, then sends two Dyntopo refinements without leaving Sculpt Mode, checks interpolated weights and locks, and exchanges multiresolution displacements. The motion scenario simulates the modal flag and performs six native translations, a cancel and a deferred change to another object. It also animates Bendy Bone scale and IK stretch across separate playheads and exchanges unkeyed axes. It also tests bone collections, local active choices and simultaneous membership and visibility edits. The modeling scenario checks a live deformed mesh, concurrent control point and per-axis changes on a weighted lattice in Edit Mode, deferred group changes, new curves, text, subdivision and UVs. It also tests Hook membership, UV projectors and split geometry. The presence scenario routes known pointer locations through the window and network stack and checks camera isolation, matching views, insertion positions, opt-out and disconnect. The ink scenario exchanges drawings and materials in Paint Mode, then races two appends to one keyframe and tests erasure. It also races whole-stroke erasures against appends and other erasures. Modern builds check nonempty layer groups, empty groups from 4.5 and layer masks from 5.2. Grease Pencil's native brush replay runs on 5.3+. Earlier versions use native drawings and stroke data operations. The shared scenario merges simultaneous edits to separate lines and checks a playhead change with a second edit to a partly animated transform. Two clients also create sparse UV, color, seam and crease layers from a shared blank state. The pipeline scenario updates a generated mesh, an animated shape key and rigid body settings from the second client. The conflict scenario forces competing writes to one vertex coordinate and checks the private recovery mesh. The dense scenario moves points in separate blocks of a 250,000-vertex edit cage. The protected scenario races different active keys and weights on the same Multires object and compares the resulting displaced surface. The resume scenario drops TLS after a patch reached the relay and before the client read its acknowledgement. Both artists keep editing and compare the final BMesh. They also edit unkeyed camera and light values offline at different animation frames. The clients simulate a stalled upload and delayed welcome processing, then verify revision 6 without reapplying local edits. The topology duet runs simultaneous extrusions and deletions with Multires, independent display levels, shape keys and sparse weights, followed by a mixed Object/Edit Mode operation. The compositor duet transfers an image inside two nested groups, races independent adjustments at different depths and paints separate pixels of a single tile on each of two images. Repeated references must preserve group identity, individual overrides and shared internal controls. The room size check uses a noisy 4096 × 4096 RGBA image, a late join and a single-tile change. For an optional high-memory check, run `blender -b --factory-startup --online-mode --python-exit-code 1 --python tests/blender_room_size.py -- --stress-tls`. This verifies a 255 MiB synthetic transfer, a late join and rejection of an oversized transaction without invalidating the room. The ensemble suite tests nine cases on two or three live clients, including reconnection, shape key persistence, object replacement, append races, delayed welcome processing, three live mesh editors, cancellation with a remote edit in flight and concurrent extrusions and deletions.

Mouse input, perceived latency, GPU shading, interaction with unrelated add-ons and real WAN connections require separate evaluation.

Use `blender -b --factory-startup --offline-mode --python-exit-code 1 --python tests/bench_textures.py -- path/to/checkout` to compare seven warm scans with and without a single edited tile. The 4K case requires the higher encoded image limit in 0.8. Use `-- path/to/checkout --pressure` to alternate between two noisy 4K images for ten single-pixel updates. Each capture must return exactly one changed tile. Use the same script and thread count to compare both versions.

Use `blender -b --factory-startup --online-mode --python-exit-code 1 --python tests/bench_live.py -- path/to/checkout` to measure a local edit round trip between audits and one UV change. Include the same Blender build, scene and script in both trials. The test includes capture, encoding and acknowledgement. It excludes network latency and drawing.

Run `blender -b --factory-startup --online-mode --python-exit-code 1 --python tests/bench_scene.py` for local medians in milliseconds. Use the same script and Blender build with each checkout. The fixture has 253 objects, 250 copied meshes and 50 extra materials. `one_move_ms` covers capture, field comparison, patch assembly and a simulated acknowledgement. `with_depsgraph_ms` adds actual Blender evaluation and notifications. `receive_ms` measures applying and reading back an already decoded position. No benchmark opens a socket or measures viewport frames.

Run `blender -b --factory-startup --offline-mode --python-exit-code 1 --python tests/bench_ink.py` from Blender 4.3 onward for synthetic Grease Pencil drawings. The fixture records serialized patch sizes, decompression counts and five measured iterations after a warm-up. It includes local receiver processing through readback and excludes the transport and GPU. Use `-- --grouped` to exercise nested layers and, starting with Blender 5.2, a layer mask. Append `-- --baseline /path/to/clean/v0.4.0/checkout` to run the same measurement against the old extension.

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

For a remote team add `--tls` and set the bind IP to the intended VPN interface. Install OpenSSL on the host. A network listener refuses to start without TLS. The console prints `READY host:port fingerprint`. The invitation format stays at bt2. Clients negotiate protocol 6 inside the connection. Assemble the private invitation as `bt2|IP|PORT|FINGERPRINT|TOKEN`. For plaintext loopback leave the fingerprint empty. Never publish or commit real invitations. Choose **Join room** on every client, including the first one. The first client seeds the room. Wait for revision 1 before inviting anyone else. Stop the relay to discard its in-memory state.

## Code map

- `relay.py` handles protocol 6 admission, membership, ephemeral TLS and ordered transactions. The first peer pins the Blender major.minor. Clients request compact acknowledgements. The relay stores the last accepted sequence and revision for up to 256 client IDs. A resume handshake supplies the previous client and room IDs. Only a matching receipt advances an in-flight local snapshot before the new room state is merged. A ping and pong measure the round trip. A 4-byte big-endian size precedes each UTF-8 JSON frame.
- `sculpt.py` uses Blender's native edit flush for completed Dyntopo strokes and handles Multires reshaping. `animation.py` handles legacy and slotted Actions. `rig.py` handles armatures and skin data. `textures.py` validates and packs tiled texture pixels.
- `presence.py` observes Blender window coordinates, handles editor matching and manages drawing callbacks. `views.py` projects working views and pointer rays. Optional visual coordinates use ephemeral presence messages with no effect on revisions.
- `pencil.py` and `pencil_legacy.py` capture modern and 4.2 Grease Pencil data. The wire representation separates stroke fields from frame metadata. Layer layout changes are structural.
- `shared.py` handles opt-in frame, output and Notes channels. `physics.py` handles supported simulation properties. `shapes.py` validates keyed meshes. `nodegroups.py` reconstructs groups in dependency order.
- `wire.py` polls non-blocking sockets on Blender's timer. `session.py` owns the connection, optional child relay, sampling, edit deferral and presence.
- `sync.py` separates the accepted and locally desired states. A stale patch is rejected and retried after three-way reconciliation. No network thread touches Blender data.
- `lattice.py` and `curves.py` map control points and layouts. `editmesh.py` validates and commits eligible changes to a wrapped BMesh between operators. `live.py` provides read-only motion previews and conflict copies. `modifiers.py` validates the mesh modifier stack and resolves references after object creation.
- `editkeys.py` projects shape layers without flushing the editor. `editweights.py` merges sparse memberships per vertex. `editmultires.py` stages displacement updates in a private copy using the original cage as a shared reference.
- `editstructure.py` stages protected topology edits on disposable Blender data. `topobundle.py` remaps the cage, keys and groups in one transaction. `gridstructure.py` transfers native per-corner displacement grids. Changes to live attribute layouts reuse a copy of the native cage, preserving hidden grids and shape IDs. `objectstructure.py` handles matching Object Mode receivers. `penciltree.py` validates the Grease Pencil layer hierarchy and mask links. `compositor.py` validates effect stacks and link cycles, then applies compatible socket changes in place.
- `topomerge.py` combines compatible changes by matching retained vertices. `layerwire.py` splits large attributes and weight groups into 4096-byte slices. Mesh caches budget 64 MiB each for local native data and compressed blocks and 16 MiB for encoded attribute slices. The texture cache has a 160 MiB budget for raw and encoded tiles. It clears on leaving a texture-sharing session.
- `scene.py` maps scene data and references. `mesh.py` validates topology and packed arrays. `shaders.py` maps built-in node types and selected RNA properties. `ui.py` registers the sidebar and lifecycle hooks.

Please include Blender version, operating system, exact steps and a minimal disposable project when reporting issues. Remove tokens and private assets first.

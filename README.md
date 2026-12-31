# BlendTogether

[Guide en français](docs/fr.md) · [Download the extension](https://github.com/Wast1d/BlendTogether/releases) · [Compatibility checks](https://github.com/Wast1d/BlendTogether/actions/workflows/compatibility.yml)

Sculpt one side of a model while another artist works on its surface, lights or camera. BlendTogether is a self-hosted Blender extension. It runs a small room server from Blender, shows who is working on which object and exchanges edits over a private network. The extension requires no account or external Python packages.

**0.8.6 is a public alpha. Start with disposable copies of the same saved project.** The room can replace matching data in memory. Keep backups outside the session. Review the [limits](#what-travels) before using it for production. Version 0.8 uses protocol 6. Use 0.8.6 on every client for weighted Dyntopo, bone parenting and same-name layer creation. The standalone relay is unchanged from 0.8.0. Peers must use the same protocol and Blender major.minor.

## First session

1. Download **blend_together-0.8.6.zip** from [Releases](https://github.com/Wast1d/BlendTogether/releases/tag/v0.8.6). Leave it zipped. In Blender, open **Edit → Preferences → Get Extensions**, open the top-right menu, choose **Install from Disk** and enable BlendTogether.
2. Enable **Allow Online Access** under **Preferences → System**. Use the same Blender major and minor version on every machine, for example 5.3.x. Open separate copies of the same .blend with matching assets and names. Start in Object Mode.
3. In the 3D Viewport or Shader Editor, press **N → Together**. Set a display name. The host enters their own private VPN IPv4 or trusted LAN IPv4, selects **Host a room** and then **Copy invitation**. For two instances on one computer, leave 127.0.0.1. If prompted by your firewall, allow only the intended private network.
4. Send the invitation privately. Guests choose **Paste invitation → Join room**. Joining can replace matching objects, geometry and materials. Local-only objects are left alone. Check the people list and any skipped items.
5. Try editing two different Principled BSDF inputs, or move a light while a teammate sculpts. Finish the stroke or transform to allow incoming changes. Stay in Edit Mode for compatible meshes, including existing shape keys, weights and Multires cages. Both people can stay in Edit Mode while moving points on the same single-user lattice. Watch for pending edits and compare results before saving.
6. Each participant saves their own file. **End room** closes the hosted server for everyone. Opening another file or leaving the active scene disconnects the session.

**Network rooms require TLS.** The host needs OpenSSL on PATH or Git for Windows. Guests use Blender's Python. Share each new invitation privately, including its secret and pinned certificate fingerprint. For a server behind a router, the optional invite IP changes only the address copied to the clipboard. The add-on does not configure routers. A private VPN is recommended. Localhost rooms can run without TLS. See [security and recovery](SECURITY.md).

For a standalone server **all** artists choose Join room. The first client publishes the initial scene. Later clients receive the room state. The room owner provides an invitation containing the address each artist can reach.

## Optional sharing

Choose these in **N → Together** before joining. Each option starts off. Enable the same ones on each participating machine.

- **Share playhead** sends the current frame and subframe. Let one person scrub or play while others follow the sampled positions. Local playback clocks can drift.
- **Share output & FPS** sends resolution, percentage, pixel aspect, transparent film, frame range, frame step and frame rate. File destinations, render engines and device settings stay local.
- **Share text named Notes** syncs only an internal Text Editor block called `Notes`. Create that block on the first artist's machine. Changes on different lines can merge while the line count stays fixed. A receiving editor keeps a copy of differing nonempty local notes on first replacement. File-backed texts, registered modules and Live Edit are excluded. Never put secrets in Notes or execute received text.

**Everyone in the room receives the shared data.** These options control publishing and applying updates on your machine. The relay has no per-user access lists.

## See where other artists are working

In **N → Together**, **Share my view** and **Share pointer & caret** control what you send. Both are enabled by default and can be changed before connecting or during a session. **Views** and **Pointers** control what you see. Keep Blender's viewport overlays enabled.

- A colored camera outline shows the other artist's working view. Click the camera button next to their name in a 3D View to match the orientation, projection, lens and focus once. This leaves the scene camera alone. Sensor fit, camera shift, zoom and viewport size can still affect framing.
- A labeled pointer marks a 3D surface or drawing plane. In empty space it uses the view pivot depth. Snapping to another Grease Pencil stroke is approximate. Pointers also appear on matching images and node trees.
- The Text Editor shows the insertion point and the pointer on a matching text block. Use the same contents for accurate positioning. Only the matching identifier and coordinates travel. Text Editor contents, file paths and keystrokes are excluded from presence messages. A 3D Text object's actual geometry and text still sync when leaving Edit Mode.
- These markers are temporary. They do not appear in renders or saved projects. They clear on disconnect and expire if the peer goes silent.

## Draw together

Add a **Grease Pencil** object and enter Draw Mode. Use a visible, unlocked layer and matching timeline frames. Strokes and erasures are sent after the gesture ends. Both artists can stay in Draw Mode. A point edit sends only the affected stroke. Separate stroke edits and concurrent additions can merge. Erasing whole strokes can merge with appending or erasing different strokes if an unambiguous original stroke survives. Coordinate full clears, reordering, material changes and edits to the same stroke. Exit Edit or Sculpt Mode on the drawing to receive waiting changes.

Blender 4.3+ can synchronize nonempty layer groups, up to 128 groups and 16 levels deep. Empty groups require Blender 4.5+. Layer masks, including inversion and visibility, require Blender 5.2+. The drawing adapter supports up to 128 layers, 4,096 frames and 500,000 points within the room size limit. Blender 4.2 supports up to 16,384 strokes with 8,192 points each. Newer releases support 32,768 strokes in total. The sidebar reports unsupported drawings. Keep backups before joining.

## Motion and modeling

The default sampling interval is **0.04 s**. Change **Interval (s)** in the Together sidebar during a session. Try 0.08 s for a slower machine. A lower value requests more samples. Actual delivery depends on Blender's timer, scene evaluation, network latency and outstanding updates.

- Move, scale or rotate existing objects. Other clients can follow your gesture. Canceling it sends the restored transform. Incoming edits wait while a transform is in progress.
- Add a lattice and a **Lattice** modifier on a mesh. Select the cage as the modifier target. Moving cage points in Edit Mode updates the evaluated mesh on the other client. On a single-user cage, changes to different points or different axes of one point merge in Edit Mode. Return to Object Mode to receive changes to resolution, interpolation, outside mode, mask or vertex groups.
- Select the same ordinary cube on both computers and press **Tab** on each. Move different vertices or move one vertex along different axes. Each artist keeps their own selection and UV pins. On an unkeyed mesh with stable indices, a vertex transform can preview in batches of 16,384 points. The active vertex's region goes first and a complete sample follows confirmation or cancellation. Remote changes wait while a local tool owns the mesh.
- Edit up to 250,000 vertices, 500,000 edges, 250,000 faces, 1,000,000 corners and 64 MiB of layers. All limits apply together, including the serialized room limit below. Concurrent connectivity changes use these same geometry limits with a smaller budget of 32 MiB of layers and a separate 32 MiB of key coordinates per version. On dense cages, merging and rebuilding Multires can pause Blender for several seconds. Wait for both clients to finish before the next topology change.
- To edit a character, select two existing shape keys on different clients or change weights on different points in one group. Key selection stays local. Shape edits publish between operations. Vertex group names and membership are shared. Use single-user meshes for weights.
- On a mesh used by one object, try extruding opposite ends in Edit Mode. The extension sends the cage, relative keys, vertex groups and embedded Multires grids together. Keep key and group lists, key relationships, modifiers and subdivision levels stable during an extrusion. You can adjust a key's slider limits, value or influence group while someone else changes a weight lock. Keep values inside the combined slider range. A first mask or seam can accompany a disjoint extrusion. Add new UV and color maps while connectivity is stable. Use the Basis key when changing connectivity with Multires. Custom normals and unsupported layers can prevent updates.

## What travels

| Area | Shared in this alpha | Local or unsupported |
| --- | --- | --- |
| Scene | Transforms, object and bone parenting, collection membership, renames, addition and removal of meshes, cameras, lights, empties, lattices, curves, text and armatures. Active camera, focus target and common object constraints | Collection hierarchy, vertex parenting, library overrides, mixed unsupported constraint stacks |
| Mesh | Base geometry, connectivity, face material indices, UV coordinates, seams, color layers, sharp edges and creases, mesh shape key geometry and values, single-user weighted topology replacements | Custom shape key timing, custom normals and unrestricted topology editing |
| Grease Pencil | Polygonal strokes, erasing, layers, keyframes, thickness, opacity, vertex colors, stroke and fill styles, material slots, grouped layers (4.3+) and masks (5.2+) | Annotations, curves, parenting, weights, custom attributes, shared drawings and brush or material texture files |
| Lattices | Cage resolution, live control points, interpolation, outside mode, weights and mesh modifier targets | Shape keys, weighted multi-user cages and cages above 32,000 points |
| Curves and text | Classic Bézier, poly and NURBS splines, handles, bevel, taper, formatted text and material slots after Edit Mode | Hair curves, surfaces, custom bevel profiles, multiple text boxes, shape keys and font file transfer |
| Sculpt | Fixed-topology positions, simultaneous mask edits and disjoint face sets, adaptive Dyntopo snapshots and Multires displacements | Concurrent Dyntopo remeshing on one object, custom brushes, stroke history and external Multires storage |
| Shading | Built-in shader nodes, links, input values, ramps, curves, layouts, material slots, new and nested shader groups, flat interfaces, world and light node trees | Scripts, interface panels and custom nodes |
| Compositing | Supported native nodes, links, frames, socket values, local render layers, still images, nested groups and repeated instances and the Blender 5.3 effect stack | Animated graphs and groups shared across roots, File Output, scripts, custom nodes, interface panels, cross-scene inputs and render results |
| Textures | Referenced still images, packed and generated images, concurrent pixel edits within 128 × 128 tiles | UDIM sets, sequences, movies, external file paths and multiview |
| Rigging | Rest bones, bone collections, parenting, poses, IK and common pose constraints, weight groups and Armature modifiers | Rig scripts, arbitrary custom properties, mixed unsupported constraint stacks |
| Animation | Active Action F-curves, including keyframes, interpolation and handles on supported object, bone, shape key, camera, light and shader properties | Drivers, NLA strips, modified or sampled curves, shared slots and exact playback timing |
| Modifiers | Selected properties in [33 mesh modifier families](blend_together/modifiers.py), including Hook, UV Project, Edge Split, Lattice, Curve, Boolean and fixed-count Array. Local-only entries can coexist with shared modifiers | Bound caches, custom falloffs and profiles, arbitrary fields, excessive subdivision or repetition |
| Geometry Nodes | Supported built-in graphs, nested groups, mesh modifiers, links, ordered multi-inputs and input overrides | Simulation zones, bakes, scripts, file inputs, string sockets and interface panels |
| Physics | Active and passive rigid bodies, gravity, world settings, selected Cloth, Soft Body and Collision properties | Simulation caches, baked data, rigid body constraints and multiple modifiers of the same physics type |
| Team | Display name, active object, mode, working view, pointer, Text Editor insertion position and connection status | Chat, Text Editor contents, 3D font insertion position, selection, matching undo histories and persistent accounts |

## Working with detailed assets

- **Curves and text** support up to 32,768 points, 1,024 splines or 8,192 characters. Install the same fonts on both machines. Modifier texture and collection references require matching local data. Use the same names for referenced objects.
- **Sculpt masks** can be created on both clients at once on a fixed mesh. Clearing a mask and painting previously unmasked points can merge. Face sets created on separate regions stay distinct even if Blender allocated the same number on both machines. Coordinate remeshing and edits to the same region.
- **Compositor groups** support eight levels of nesting, 32 group instances per root and 512 nodes across the scene, counting repeated instances. A group can appear multiple times in one graph with different input values. Keep its references inside one root and use flat socket interfaces. Detached branches stay local after structural edits. The group data-block names stay local. Both clients must share textures to include still images inside these groups.
- **Hook** can bind up to 250,000 explicit vertex indices. Blender updates these on leaving Edit Mode. Prefer vertex groups for topology changes. Custom falloff curves stay local.
- **Dyntopo** sends a mesh snapshot after completed strokes on an active single-user mesh without shape keys, Armature, Multires or explicitly indexed Hook modifiers. Existing vertex groups and their interpolated weights travel with each valid mesh. Keep the group list and names stable. Keep one sculptor per adaptive mesh. Incoming changes to that mesh wait until Dyntopo ends. During another active editing mode, a modal tool or a render, automatic sampling may wait. Use **Publish and exit Dyntopo** to finish or to publish a protected mesh.
- **Multires** uses the finest evaluated surface and Blender's native reshape operation. Keep a single-user mesh with a standalone, internally stored Multires modifier. Artists can move the Edit Mode cage together while retaining displacement grids. A sculptor can send a finished surface change to an artist still editing the cage. Relative shape keys and groups can coexist with Multires. Viewport, render and sculpt levels can change independently while artists extrude separate regions. Changing only those settings in Edit Mode skips surface reconstruction. Up to 8 levels and 2 million evaluated vertices are permitted. Destructive level removal stays local.
- **Bone collections** on a local single-user armature share hierarchy, sibling order, membership, visibility and solo in Object or Pose Mode. Limits are 512 collections, 32 levels and 65,536 memberships. Active and expanded collections stay local. Keep animation on the rig object. Animation on the Armature data itself disables collection sharing.
- **Animation and rigs** use a channel per curve and a single rest skeleton per armature. Supported pose curves include Bendy Bone controls and IK settings such as stretch. Use visible, single-user rigs, return to Object Mode for rest bone changes, and coordinate bone renames. Mesh shape keys support up to 512 keys and 8 million key points within the room size limit. Animated key layouts permit additions at the end. Removing unanimated keys makes a local recovery mesh named `BT Backup - …`. Undo stays local.
- **Share textures** is on by default. It publishes supported images referenced by shared shader or compositor trees. Separate pixels can merge even within the same tile. If two edits disagree on one pixel, the first accepted RGBA value wins and the client reports the conflict. Disable sharing before joining to skip sending and applying pixel edits. The server still sends shared data to every member. A first remote edit of an existing image makes a backup data-block and remaps users to a packed copy. Save locally painted source images yourself. Up to 4096 pixels per side for byte images, 2048 for floating-point images and 96 MiB encoded per image.
- Object names establish identity on first join. The same open scene remembers managed objects when it reconnects to the same running room. Closing Blender or reloading a project loses that association. Coordinate creation and renaming to avoid collisions. Materials, images, collections and meshes can affect other scenes using them. Remote removal unlinks objects and keeps their data-blocks with a fake user. Work in a single scene on isolated copies.

## How concurrent editing works

After the initial snapshot, the relay orders changes by revision. A client with pending edits combines compatible changes and retries. Artists can edit separate shader inputs, different axes of a vertex, different channels in a UV or color layer and independent components of object translation or scale in an unchanged parent frame. Large attribute layers and weight groups travel in 4 KiB blocks before compression.

On a fixed mesh, two artists can create a UV or color layer with the same name and fill different entries. Each artist must leave more than half of the new layer at the blank value of (0, 0) for UVs or opaque white for colors. If entries overlap, the first accepted UV pair or RGBA value stays together. Coordinate full unwraps and copied layers. A mesh supports up to eight UV maps.

Independent topology edits can merge when the surviving vertices are identifiable and the edited regions are disjoint. Opposite extrusions and face deletions are covered. For a cage with relative shape keys, concurrent topology merges also require at most 32 MiB of key coordinates per version. A separate sculpt edit can survive a topology change outside the affected area. Overlapping edits, ambiguous positions, reordered vertices, changes to layer layouts and incompatible grids can rule out a merge. Coordinate remeshing with the other artists.

For incompatible edits or two changes to the same coordinate, the first accepted version takes priority. Check the sidebar for conflicts and unsupported changes. On the first eligible conflict per mesh per session, the losing client keeps a local **BT Conflict - …** mesh data-block. To inspect it, save a separate file, disconnect, add an object and select the saved mesh in Object Data Properties. This keeps base geometry and eligible shape keys, weights and embedded grids. To inspect recovered displacement, add a Multires modifier to the recovery object. It omits modifier stacks, animation and a history of subsequent edits. Undo is local and can publish another change.

For a temporary connection loss, keep the file and scene open. After 35 seconds without upload progress, the client can reconnect even when presence messages still arrive. The client attempts to resume up to six times with increasing delays. It checks the original relay identity and room ID, recovers a missing acknowledgement if available, then merges newer edits using the same conflict rules. A new room or certificate requires a fresh invitation. A manual join applies room state and can replace your local work. Save a separate copy before rejoining. The sidebar reports round-trip time to the relay, including Blender timer delays.

One server holds one room in memory. It accepts up to 32 connections and a serialized room just under 256 MiB, including compressed mesh blocks and JSON encoding. This is a transfer limit. RAM use can be several times larger. Start small. Large models, busy scenes and slow networks may stall updates. The Blender timer operates on the main thread. A separate Python process runs the relay.

## Compatibility and development

The extension format targets Blender 4.2 and later. The [headless workflow](.github/workflows/compatibility.yml) checks the highest stable patch of every series from 4.2, including newly discovered series. It runs on pushes, pull requests, manual dispatch and Mondays at 05:37 UTC. A new release may need code changes. Check the latest run before upgrading. Keep everyone on one major.minor series per room.

The [0.8.6 headless report in French](docs/verification-0.8.6-fr.md) covers the tested scenarios and limits. See [development and tests](docs/development.md) to build the ZIP, run a standalone relay or reproduce the two-client race.

This is an independent implementation inspired by the collaboration problem explored by [Ubisoft Mixer](https://github.com/ubisoft/mixer). It does not use Mixer code or its protocol. Licensed under [GPL-3.0-or-later](LICENSE).

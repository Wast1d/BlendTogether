# BlendTogether

[Guide en français](docs/fr.md) · [Download the extension](https://github.com/Wast1d/BlendTogether/releases) · [Compatibility checks](https://github.com/Wast1d/BlendTogether/actions/workflows/compatibility.yml)

Sculpt one side of a model while another artist works on its surface, lights or camera. BlendTogether is a self-hosted Blender extension. It runs a small room server from Blender, shows who is working on which object and exchanges edits over a private network. The extension requires no account or external Python packages.

**0.1.0 is a public alpha. Start with disposable copies of the same saved project.** The room can replace matching data in memory. Keep backups outside the session. Review the [limits](#what-travels) before using it for production.

## First session

1. Download **blend_together-0.1.0.zip** from [Releases](https://github.com/Wast1d/BlendTogether/releases/tag/v0.1.0). Leave it zipped. In Blender, open **Edit → Preferences → Get Extensions**, open the top-right menu, choose **Install from Disk** and enable BlendTogether.
2. Enable **Allow Online Access** under **Preferences → System**. Use the same Blender major and minor version on every machine, for example 5.3.x. Open separate copies of the same .blend with matching assets and names. Start in Object Mode.
3. In the 3D Viewport or Shader Editor, press **N → Together**. Set a display name. The host enters their own private VPN IPv4 or trusted LAN IPv4, selects **Host a room** and then **Copy invitation**. For two instances on one computer, leave 127.0.0.1. If prompted by your firewall, allow only the intended private network.
4. Send the invitation privately. Guests choose **Paste invitation → Join room**. Joining can replace matching objects, geometry and materials. Local-only objects are left alone. Check the people list and any skipped items.
5. Try editing two different Principled BSDF inputs, or move a light while a teammate sculpts. Finish the stroke or transform to allow incoming changes. Return to Object Mode to share Edit Mode work or receive topology changes. Watch for pending edits and compare results before saving.
6. Each participant saves their own file. **End room** closes the hosted server for everyone. Opening another file or leaving the active scene disconnects the session.

The invitation contains a secret token. **Traffic is unencrypted.** Only connect to people and servers you trust. Use an encrypted private VPN across the internet. Never forward the relay port publicly. Every participant can change scene data and exhaust local resources. See [security and recovery](SECURITY.md).

## What travels

| Area | Shared in this alpha | Local or unsupported |
| --- | --- | --- |
| Scene | Transforms, basic object parenting, collection membership, renames, additions and removals of meshes, cameras, lights and empties | Collection hierarchy, library overrides, constraints, rigging, keyframes, playback, simulation and render settings |
| Mesh | Base geometry, connectivity, face material indices, UV coordinates, seams, color layers, sharp edges and creases | Shape keys, custom normals, weights, Multires, Dyntopo, live Edit Mode operations |
| Sculpt | Vertex positions on fixed topology, sculpt mask and face sets | Brush settings, cursor, stroke history, multi-resolution displacement |
| Shading | Common built-in shader nodes, links, input values, ramps, curves, layouts, material slots, existing group internals, world and light node trees | Image file transfer, painting texture pixels, new group interfaces, scripts, custom nodes, Geometry Nodes graphs |
| Modifiers | Selected settings of Bevel, Mirror, Solidify, Subdivision Surface, Array, Smooth, Decimate, Triangulate and Weighted Normal on supported stacks | Mixed unsupported stacks, object references, arbitrary settings and high amplification settings |
| Team | Display name, active object, mode and connection status | Chat, viewports, selection, matching undo histories and persistent accounts |

Referenced images, existing groups and other dependencies need matching names on each computer. Pack assets into the starting file or distribute them separately. Object names establish identity on join. Coordinate creation and renaming to avoid collisions. Materials and meshes shared by multiple objects can affect other scenes that use them. Removing an object unlinks it on other peers and keeps its data-block with a fake user. Work in a single scene on isolated copies.

## How concurrent editing works

Only changed fields travel after the initial snapshot. A relay assigns increasing revisions. When two edits race, the client merges changes and resubmits against the accepted revision. Separate shader inputs and distinct vertices in the same 256-vertex chunk can merge. For competing edits to one vertex, one field, a ramp, an attribute layer or a modifier stack, the first accepted version wins. Connectivity changes are atomic for the whole mesh. Coordinate any remeshing. Conflicts and unsupported updates appear in the sidebar. If data diverges, save separate copies and restart from a reviewed file. Undo is local and can publish another change.

One server holds one room in memory. It accepts up to 32 connections and a serialized room just under 64 MiB, including compressed mesh blocks and JSON encoding. These are limits, not performance targets. Start small. Large models, busy scenes and slow networks may stall updates. The default sampling interval is 0.2 s. The Blender timer operates on the main thread. A separate Python process runs the relay.

## Compatibility and development

The extension format targets Blender 4.2 and later. The [headless workflow](.github/workflows/compatibility.yml) checks the highest stable patch of every series from 4.2, including newly discovered series. It runs on pushes, pull requests, manual dispatch and Mondays at 05:37 UTC. A new release may need code changes. Check the latest run before upgrading. Keep everyone on one major.minor series per room.

See [development and tests](docs/development.md) to build the ZIP, run a standalone relay or reproduce the two-client race.

This is an independent implementation inspired by the collaboration problem explored by [Ubisoft Mixer](https://github.com/ubisoft/mixer). It does not use Mixer code or its protocol. Licensed under [GPL-3.0-or-later](LICENSE).

# Security and recovery

BlendTogether 0.1 is intended for mutually trusted collaborators. A room token grants read and write access to everyone who knows it. The relay uses plaintext TCP, including the initial token and scene data. Use loopback for local testing and an encrypted private VPN outside a trusted local network. Bind only the intended interface. Keep the port behind your firewall. The manual server accepts an explicit bind address, so check it before starting.

- Treat invitations like passwords. Anyone with one can edit data, disconnect clients through resource exhaustion or submit malformed content. A new hosted room creates a fresh token. Clear shared clipboards after use.
- Use isolated project copies. Joining applies matching names in memory. Shared data-blocks and collections may also be used in other scenes. The extension cannot guarantee safe recovery through Blender undo.
- The extension exchanges structured data and compressed arrays. It never needs a collaborator to provide a Python program or a path to load. Validation and size limits reduce accidental damage. They cannot isolate Blender or its native code from malicious input.
- The relay keeps state in RAM. If a connection drops, save a new local copy before rejoining. Rejoining takes the current room state for matching data. If a change is missing or a conflict is reported, compare saved copies before continuing.
- Report security issues through GitHub private vulnerability reporting if available. Avoid posting real invitations, private scenes, or sensitive logs publicly.

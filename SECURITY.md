# Security and recovery

BlendTogether 0.4 is intended for mutually trusted collaborators. A room token grants read and write access to everyone who knows it. Network listeners require TLS 1.2 or newer. Clients compare the server certificate with the SHA-256 fingerprint in the invitation before transmitting the room token. Each relay launch generates a fresh self-signed certificate. Distribute invitations through a private, authenticated channel. Never accept a replacement invitation from an unknown sender.

Localhost can still use plaintext. For network rooms, prefer an encrypted private VPN. Bind only the intended interface. TLS protects transport but does not prevent denial of service or malicious edits by authenticated peers. The add-on does not open firewall rules or forward router ports. Avoid exposing a persistent listener to the public internet.

- Treat invitations like passwords. Anyone with one can edit data, disconnect clients through resource exhaustion or submit malformed content. A new hosted room creates a fresh token. Clear shared clipboards after use.
- The view and pointer toggles start enabled. The relay holds the last sample per connected artist in memory. Samples can include a view pose, coordinates, a match identifier derived from editor data names and the position in a text block. A matching identifier can reveal which known document is open. Disable sharing before joining if these details are sensitive. Hiding other artists' markers only affects your display.
- Use isolated project copies. Joining applies matching names in memory. Shared data-blocks and collections may also be used in other scenes. The extension cannot guarantee safe recovery through Blender undo.
- The extension exchanges structured data and compressed arrays. It never needs a collaborator to provide a Python program or a path to load. Validation and size limits reduce accidental damage. They cannot isolate Blender or its native code from malicious input.
- The relay keeps state in RAM. If a connection drops, save a new local copy before rejoining. Rejoining takes the current room state for matching data. If a change is missing or a conflict is reported, compare saved copies before continuing.
- Report security issues through GitHub private vulnerability reporting if available. Avoid posting real invitations, private scenes, or sensitive logs publicly.

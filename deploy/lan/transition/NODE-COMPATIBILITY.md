# Serving source compatibility

Compared the complete services/node-agent and packages/contracts-go trees of
1efea494f026e932360c35ae811b6423d874a2e7 and c670a850fd2d7740d8a2758e377847f1ad1f7c57.
Their common base is 142b517f. The prior candidate must not be deployed.

| Surface | Difference and disposition |
|---|---|
| Serving CLI | Started from the operating revision's main.go. Retained all its flags and exclusive floor-mode argument validation. Added the verify-transition and transition-receipt commands and their role argument. |
| Renewal evidence | Ported all three runtime floor files, all three transport floor/canonical files and the CLI argument test verbatim from the operating revision. These include Linux observer and non-Linux refusal, signed nonce, serving PID and executable binding. |
| Serving configuration | Existing tenant, node, epoch, profile, image, executable, state, public-key, TLS, peer-policy, object-root and storage-policy flags retain their owner and meaning. The signed deviceFiles binding adds explicit directory and role-relative paths for the public TLS and policy files. |
| Policy and journal formats | All operating runtime and transport sources, tests and serialized floor formats are retained. Transition claims and terminal markers occupy separate files. The old floor is read while the real server holds its journal lock. |
| Heartbeats | Serving listener, mTLS peer identity checks, request/response wire types and public Go contracts are unchanged. |
| Execution | Permit validation, runner, recovery, reconciliation, Docker engine, object transfer and storage handlers remain from the same operating source. A separate recovery-custody executable is not an inv-node subcommand. |
| Offline migration tools | The 112 migrationverify files and 31 internal/migrationcontext files from the operating tree are offline tooling/tests/resources. No serving-package import reaches them. They remain in the source revision for that separate workflow; they are not linked into this node image. |
| Module dependencies | Identical node go.mod at the two compared revisions and no differences under packages/contracts-go. The node has since moved from Go 1.23.12 to Go 1.26.12 and from golang.org/x/text v0.14.0 to v0.39.0 for security fixes, so go.mod, go.sum and the executable differ from both revisions. |

Recheck with `git diff --exit-code 1efea494 HEAD -- services/node-agent/runtime services/node-agent/transport services/node-agent/transfer services/node-agent/internal/wire packages/contracts-go`.
Compare CLI help from both built inv-node executables. For the shipped binary
use Go's linux/amd64 dependency graph and inspect the OCI revision, the loaded
image ID and extracted executable SHA-256. A successful build alone cannot
establish runtime compatibility.

The transition source build uses `deploy/lan/Dockerfile.node.transition-remote` from the repository root. The historical remote build recipe remains pinned by the pilot evidence. The hosted binary build uses `deploy/lan/Dockerfile.node` and compares its approval path with the packaged OCI image.

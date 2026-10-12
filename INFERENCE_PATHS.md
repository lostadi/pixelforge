# PixelForge inference path inventory

Reviewed against the Oct 12, 2026 device snapshot and the source exported here.
The export fixes the earlier gap where GitHub contained inventories but the
service implementation was readable only inside the excluded local payload.
File hashes establish what was captured; they do not establish fresh inference.
The snapshot's checks and explicit non-inference boundary remain in
[`VALIDATION.json`](VALIDATION.json).

## Inference routes and interfaces

The active Gemma 4 E2B profile selects `litert-npu`, a Tensor G5 `.litertlm`
model, LiteRT-LM C API and GoogleTensor dispatch 2.2.0. The Python backend
selector has a separate retained CPU path and rejects unsupported backend
names; it does not substitute CPU when the selected NPU engine fails.
Sources: [active profile](source/ostadix-voice/runtime/local-model.json),
[backend selector](source/ostadix-voice/local_runtime.py#L330).

The native host explicitly passes `"npu"` to the C API and supplies the
dispatch-library directory. The service uses a private Unix control socket;
the Python NPU adapter talks to the resident host through stdin/stdout pipes.
There is no OpenAI-compatible inference HTTP endpoint on this active NPU
path. The `/v1/chat/completions` request appears in the retained CPU
`LlamaEngine`, and the browser HTTP server serves a separate application API.
Sources: [native settings](source/ostadix-voice/runtime/npu/resident.c#L241),
[Unix server](source/ostadix-voice/local_runtime.py#L661),
[NPU process](source/ostadix-voice/npu_runtime.py#L212),
[CPU HTTP request](source/ostadix-voice/local_runtime.py#L266),
[browser handlers](source/ostadix-voice/server.py#L130).

The independent Termux path avoids the AICore model loader, but it still
depends on the device's vendor implementation: its process library path
includes `/vendor/lib64`. Historical notes describe execution through the
vendor Tachyon service and a failed load when the vendor library search path
was omitted. These are historical observations, not measurements repeated
for this publication. Sources: [NPU environment](source/ostadix-voice/npu_runtime.py#L210),
[historical runtime report](source/ostadix-voice/runtime/npu/runtime_manifest.json#L36).

The separate Gemini Nano route loads recovered factory assets through the
installed AICore process and connects explicitly selected requests to Ostadix.
Its activation and compatibility checks remain device-specific. This does not
establish a GPU path, Play Feature Delivery design or attestation failure from
source alone. Sources: [extension mechanism](source/OSTADIX/apps/aicore-ostadix-extension/README.md),
[Nano loader](source/OSTADIX/apps/aicore-ostadix-extension/app/src/main/java/org/ostadix/aicore/extension/NanoLocalProbe.java),
[compatibility gate](source/OSTADIX/apps/aicore-ostadix-extension/app/src/main/java/org/ostadix/aicore/extension/ExtensionGate.java).

## Dispatch-version correction

The capture code excludes the expanded 2.1.6 and 2.2.0 dispatch directories
and separately captures the active library named by the four-artifact
profile. It also captures the two release ZIPs. The NPU inventory contains
the active 2.2.0 `.so`; it does not contain an expanded 2.1.6 `.so`.
Sources: [capture selection](capture.py#L170),
[NPU file inventory](inventory/npu.json).

Changing only `dispatch_library_path` is not a valid version-swap experiment:
the adapter checks its SHA-256, all required profile fields and the artifact
directory before starting the process. The historical runtime report already
records an actual 2.1.6 model-run failure, so that version is not an equally
supported candidate. An isolated comparison would require matching candidate
hashes and ABI compatibility, without editing the active service profile.
Sources: [artifact verification](source/ostadix-voice/npu_runtime.py#L63),
[profile validation](source/ostadix-voice/npu_runtime.py#L93),
[recorded 2.1.6 failure](source/ostadix-voice/runtime/npu/runtime_manifest.json#L29).

## What each check establishes

| Check | Meaning and source |
| --- | --- |
| `c --local-status` or `local_service.py --status`, as the normal Termux user | Lifecycle metadata; neither proves a generated answer. [CLI](source/ostadix-voice/local_service.py#L346), [usage](source/ostadix-voice/README.md#L141) |
| `/local ask REQUEST` in the installed interface | A new requested local-model task. Inspect completion, answer and backend; startup/status alone is insufficient. [Usage](source/ostadix-voice/README.md#L104) |
| `c --optimizer-status` and `c --optimizer-history` | Read-only observations; these commands do not start the monitor or model. [Usage](source/ostadix-voice/README.md#L209) |
| Optimizer policy/tuner inspection | The policy adjusts CPU scheduling priority of verified owned host threads; it does not directly set TPU frequency. The guardian is recovery-only. [Policy](source/ostadix-voice/optimizer.py#L523), [scope](source/ostadix-voice/README.md#L221), [guardian](source/device/guardian.py#L2) |
| Explicit Nano diagnostic through the original procedure | Requires the receiver, matching Google packages, framework scope, activation, assets and authorized broadcast. A token plus 191 files alone is insufficient. [Procedure](source/OSTADIX/apps/aicore-ostadix-extension/README.md#L83) |
| `ostadix_assistant_service.py check` | A new harmless Ostadix computation over the HTTPS/MCP bridge, not a Nano inference test. [Implementation](source/OSTADIX/scripts/ostadix_assistant_service.py#L132) |
| `check_assistant_permissions.py --probe-transport` | Identity, permission and transport checks; source and named probes define its limits. [Implementation](source/OSTADIX/scripts/check_assistant_permissions.py) |

No live inference, dispatch-version swap, optimizer change or Android
installation was performed to produce this source inventory. Offline adapter
and native protocol test results are recorded separately in
`SOURCE_VALIDATION.json`.

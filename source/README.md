# Reviewable integration source

These files were copied from the Oct 12, 2026 local snapshot without changing
their bytes. `../SOURCE_MANIFEST.json` records the mapping and hashes. The
LiteRT C API license was extracted from its captured release archive. No live
credential file, signing key, APK, model weight or conversation store is here.

| Location | Implementation |
| --- | --- |
| `ostadix-voice/local_service.py` | Service enablement, supervision and Termux Boot setup |
| `ostadix-voice/local_runtime.py` | Private Unix control socket, job queue and explicit backend selection |
| `ostadix-voice/npu_runtime.py` | Artifact validation, resident NPU subprocess and pipe protocol |
| `ostadix-voice/runtime/npu/resident.c` | LiteRT-LM C API host explicitly selecting `npu` |
| `ostadix-voice/runtime/local-model.json` | Active model/runtime artifact pins; no weights |
| `ostadix-voice/optimizer*.py` | Observation, policy and CPU host-thread priority tuning |
| `device/guardian.py` | Root recovery watchdog that launches the ordinary-user optimizer |
| `OSTADIX/apps/aicore-ostadix-extension/` | Nano diagnostic receiver, Gemini selection hooks and result viewer |
| `OSTADIX/apps/android-terminal/` | Terminal/runtime bridge and AppFunction service |
| `OSTADIX/scripts/ostadix_appfunction_host.py` | HTTPS bridge to the Ostadix MCP process |
| `OSTADIX/tools/nano-factory-reader/` | Factory-model reconstruction tooling |

The original voice README and `runtime/npu/runtime_manifest.json` include
historical observations. Their recorded inference results are not new tests
performed for this export. The active `local-model.json` is authoritative for
the captured artifact hashes; older historical reports may record earlier
resident-host builds.

The Python service and native protocol can be tested without model assets:

```sh
cd source/ostadix-voice
python3 -m unittest discover -s tests -p test_npu_runtime.py
python3 -m unittest discover -s tests -p test_local_runtime.py
python3 -m unittest discover -s tests -p test_local_service.py
python3 -m unittest discover -s tests -p test_local_assistants.py
python3 -m unittest discover -s tests -p 'test_optimizer*.py'
python3 runtime/npu/test_resident_protocol.py
```

The last command compiles the real native host against a deterministic test
stub using the script's hardcoded Termux Clang path,
`/data/data/com.termux/files/usr/bin/clang`; it needs that compiler and an
Android-compatible execution environment. Desktop execution requires adapting
that compiler invocation. It neither links the Google runtime library nor
uses the TPU. Tests requiring an ordinary application UID can skip under root.
`integration_*.py` scripts can operate the live phone and are not part of these
offline checks.

This is inspectable integration source, not a complete standalone rebuild of
the Android apps or the Ostadix compiler. Android builds additionally need
the full OSTADIX compiler checkout, SDK, libxposed API AAR and pinned native
artifacts. Running the NPU engine needs the model and runtime libraries in the
private payload, plus the matching Android vendor services.

The OSTADIX source retains its original `OSTADIX/LICENSE` and `NOTICE`.
The LiteRT C API headers retain their Apache-2.0 notices and license. The
separate voice source had no license file in its captured directory; this
export does not assign it a new license.

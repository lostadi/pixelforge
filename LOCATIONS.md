# Recovered locations

| Component | Original Android location |
| --- | --- |
| Canonical source and assistant extension | `/data/data/com.termux/files/home/OSTADIX/` |
| Deployed Gemini HTTPS host | `/data/local/ostadix-assistant/` |
| Private HTTPS configuration/certificate/key | `/data/data/com.termux/files/home/.config/ostadix/gemini/` |
| Assistant boot service | `/data/adb/service.d/40-ostadix-assistant.sh` |
| Nano manifest and recovered factory assets | `/data/data/com.google.android.aicore/files/ostadix-nano-probe/` |
| Additional Nano model fragments referenced by manifest | `/data/local/tmp/ostadix-nano-rebuild-20260917/model/` |
| Independent local agent and NPU service | `/data/data/com.termux/files/home/ostadix-voice/` |
| Active NPU model profile | `/data/data/com.termux/files/home/ostadix-voice/runtime/local-model.json` |
| Gemma weights, resident executable, C API and dispatch | `/data/data/com.termux/files/home/ostadix-voice/runtime/npu/` |
| Exact paired Ostadix checkout for the local agent | `/data/data/com.termux/files/home/ostadix-voice/runtime/ostadix/checkouts/11b9a748362795887d4f4709eaeb84c00b955458/` |
| Local service boot hook | `/data/data/com.termux/files/home/.termux/boot/70-ostadix-local` |
| Optimizer guardian and boot hook | `/data/adb/ostadix-optimizer/guardian.py`, `/data/adb/service.d/82-ostadix-npu-optimizer.sh` |
| Root CLI module | `/data/adb/modules/ostadix-cli/` |
| Vector framework and scope database | `/data/adb/modules/zygisk_vector/`, `/data/adb/lspd/config/modules_config.db` |

Installed package paths and versions are in `packages.json`; APKs and installed
native libraries are present at their recorded locations under `payload/`.
Android's `/data/user/0/<package>` paths in the Nano manifest refer to the
same app data as `/data/data/<package>`; the snapshot stores the latter.

The live directory is `/data/data/com.termux/files/home/ostadix-device-bundle/`.
`/root/ostadix-device-bundle` is a convenience symlink inside the Linux workspace.

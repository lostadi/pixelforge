![PixelForge](.github/assets/portfolio-banner.svg)

# PixelForge

**A phone-sized systems lab for local inference.**

I built PixelForge around the Pixel 10 Pro: local model services, Android integration, resident NPU execution, and the tooling needed to understand what actually ran.

There are several paths here. The captured Gemini Nano integration, the LiteRT-LM resident host, and the GGUF matrix compiler have different dependencies and evidence. Keeping those paths explicit is part of the project.

## Start here

Use [the source map](source/README.md) to navigate the captured integration. For the GGUF path, start with [the compiler guide](tools/arm_npu/GGUF_COMPILER.md).

The source map lists tests that can exercise service and protocol behavior without model weights. Hardware execution requires the matching Android vendor services, runtime artifacts, and model assets; a desktop checkout alone does not supply them.

## In the source

| File | Responsibility |
| --- | --- |
| [source/ostadix-voice/local_runtime.py](source/ostadix-voice/local_runtime.py) | Private local socket, job queue, cancellation, and backend selection |
| [source/ostadix-voice/npu_runtime.py](source/ostadix-voice/npu_runtime.py) | Artifact checks and supervised resident NPU protocol |
| [source/ostadix-voice/runtime/npu/resident.c](source/ostadix-voice/runtime/npu/resident.c) | LiteRT-LM C API host requesting the NPU backend |
| [tools/arm_npu/compile_gguf.py](tools/arm_npu/compile_gguf.py) | GGUF matrix selection, disk planning, persistent native artifacts |
| [tools/arm_npu/test_compiled_model.py](tools/arm_npu/test_compiled_model.py) | Compiled artifact behavior tests |
| [source/OSTADIX/apps/aicore-ostadix-extension/README.md](source/OSTADIX/apps/aicore-ostadix-extension/README.md) | Android Nano integration map |

## Scope

An NPU matrix artifact is not a complete language-model architecture. The GGUF path delegates the forward graph to its architecture engine; attention, normalization, sampling, and other operations can remain on CPU. The LiteRT host also permits auxiliary CPU work.

Historical benchmark and capture records are retained with their context. This README does not turn those records into a new device test or make a performance claim across models or phones. Models, private addons, signing material, and vendor binaries are separate from the reviewable source.

## Authorship and licenses

My integration sits on upstream LiteRT, llama.cpp/ggml, Ostadix, and Android components. Keep their notices and source obligations: [ggml notice](tools/arm_npu/LICENSE.ggml), [LiteRT notice](tools/arm_npu/LICENSE.litert), and [Ostadix license](source/OSTADIX/LICENSE).

---

<details>
<summary>Previous technical documentation</summary>

This material is retained from the preceding source snapshot. It may include historical names, setup assumptions, experimental claims, and dated results. The project scope above describes what is included here; retaining a result is not a new validation run.

# Ostadix Pixel 10 Pro integration snapshot

This repository exposes the recovered Ostadix/Gemini Nano integration and
the separate Gemma 4 E2B LiteRT NPU setup on a Pixel 10 Pro. The reviewable
service implementation, native host, Android integration and tests are under
[`source/`](source/README.md). See the [inference path inventory](INFERENCE_PATHS.md)
for mechanisms, interfaces and evidence boundaries.

The [benchmark guide](BENCHMARKS.md) covers fresh functionality checks, latency,
memory capacity, model selection and power telemetry. `benchmark.py` inspects
the device by default; `--run` sends a bounded test suite to its existing NPU
service from ordinary Termux. It does not restart or replace the deployment.
The complete user-selected `huihui-ai/Huihui-MiniCPM5-2B-abliterated` model
also runs through a mixed CPU/NPU path compiled locally on this ARM64 phone.
All dense weight projections execute on the NPU. See [offline setup and usage](ARM_NPU.md),
[measured custom-model results](benchmarks/20261013-native-huihui/README.md),
and [other model conversion status](CUSTOM_MODELS.md).

The [general GGUF compiler](tools/arm_npu/GGUF_COMPILER.md) now uses a pinned
llama.cpp architecture engine, decodes 35 GGUF weight formats, and saves reusable
device-specific NPU matrix code. It also ran the installed Huihui LFM2.5 1.2B
model, with both generated tokens matching the same published CPU engine,
covering prefill and one recurrent decode step. See the
[GGUF validation evidence](benchmarks/20261013-gguf-compiler/README.md).
Unknown graph operations, indexed MoE experts and split shards remain explicit
limitations; architecture recognition alone is not hardware validation.

The [standalone compiler kit](https://github.com/lostadi/pixelforge/releases/tag/gguf-compiler-stress-20261013)
is a self-extracting offline package containing the ARM engine, native helper,
rebuild source and Python wheels. Supply your own GGUF weights and use the
matching rooted Tensor G5 Android runtime with Ubuntu ARM64/Python 3.12.
The compiler guide includes extraction, setup and compilation commands.
The [single-file Ostadix launcher](integrations/ostadix/README.md) embeds this
kit. [Stress validation](benchmarks/20261013-stress/README.md) records parser
fuzzing, artifact races, native protocol checks and repeated real NPU execution.

The private offline directory on the original device additionally contains
the `payload/`: deployed APKs, model weights, native runtime binaries, Termux
runtime dependencies, host credentials, activation settings and boot scripts.
That large private payload is excluded from GitHub; a clone contains source
and packaging tools, and cannot restore the device by itself.

The restoration payload uses the original absolute-path layout under `payload/`.
`manifest.json` records every file's SHA-256, size, owner, mode, group and source.
`packages.json` identifies the installed APK versions. `settings.json` contains
the integration's activation values. No chat history, jobs, live service PIDs
or ordinary user conversations were captured.

The payload has 20,021 files and 12,416,608,235 logical bytes (about 11.6 GiB).
See `VALIDATION.json` for the checks performed and `LOCATIONS.md` for the
original Android paths. Smaller [group inventories](inventory/groups.json),
[NPU inventory](inventory/npu.json) and [Nano inventory](inventory/nano.json)
allow inspection without reading the entire 10 MB manifest.

`SOURCE_MANIFEST.json` records each exported source file's original location,
size and SHA-256. `export_source.py` copies code from the verified local
snapshot; it never reads live credentials or changes deployed code. The source
export and its tests are distinct from the original snapshot validation.

## Use

```sh
sh setup.sh verify
sh setup.sh unpack /path/to/empty/staging-directory
sh setup.sh install
```

`verify` checks the entire offline payload. `unpack` copies files into a staged
filesystem without touching the installed setup. `install` prints a review-only
plan. Staging can select a group with `--group npu`, for example.

From an idle **Android root terminal**, after reviewing the plan:

```sh
sh setup.sh install --apply
```

Different existing files require the explicit `--overwrite` option. Files
replaced that way are backed up privately under `restore-backups/`. This is a
file backup, not a transactional rollback of Android package installation or
settings. Installation refuses a different firmware, different Google APKs,
a changed Termux account ID, or live captured service supervisors. It restores
owned files, installs the Ostadix APKs, merges only the Ostadix extension's
Vector module/scope, grants result notifications and restores activation.
It does not automatically reboot. Reboot afterward to reload the hooks.

Direct Android Binder calls from the Linux root fail because its Binder paths
do not resolve. Android commands work when launched in the host Android root
with `chroot /proc/1/root`; verification and staging also work in Ubuntu.
The restoration installer was not applied to this running device.

To start and check the assistant after restoration/reboot:

```sh
python /data/data/com.termux/files/home/OSTADIX/scripts/ostadix_assistant_service.py start
python /data/data/com.termux/files/home/OSTADIX/scripts/ostadix_assistant_service.py check
python /data/data/com.termux/files/home/OSTADIX/scripts/check_assistant_permissions.py --probe-transport
```

The `check` command executes a harmless new Ostadix computation; it does not
prove Nano inference. Use `Use Ostadix: compute 17 + 25` in Gemini for an explicit
local Nano request and inspect Ostadix Results. The independent NPU service uses
the captured `ostadix-voice/local_service.py` and its Termux Boot resume hook.
Its original CLI/activation instructions are in the captured voice README.

## Export as one self-extracting file

```sh
sh setup.sh pack /external/storage/ostadix-pixel.run
sh /external/storage/ostadix-pixel.run /destination/ostadix-device-bundle
```

The exported file embeds the offline directory, including the large payload
and private custom-model addon. Derived custom-model virtual environments,
result/validation outputs and Python bytecode caches are excluded. After
extraction, `python3 tools/arm_npu/runtime.py setup` recreates the custom-model
environment offline from pinned wheels and installs its included native helper.
Extraction needs `sh`, `awk`, `tail`, `tar` and gzip support; verification and
restoration need Python 3. This export uses no download or source checkout.
Write it to storage with enough room. The device has limited free space, so a
full second archive was not created locally.

Many large files in this directory are hard links to the captured originals.
They remain available if an original pathname is removed; modifying either
linked copy in place changes the shared bytes. Hash verification detects that.
Copy the complete directory to another filesystem or use `pack` for an
independent snapshot. `unpack --hardlink` is available for space-efficient
inspection on the same filesystem; never edit such a staging tree.

## Hardware and portability

This is a reconstruction of this configured, rooted Android device, not a
generic fresh-phone installer. Android 17, matching Tensor G5 firmware/vendor
TPU services, compatible Google system apps, an initialized Termux account,
and the existing KernelSU/Zygisk/Vector boot infrastructure are prerequisites.
Read-only system partitions are reference information, not installation targets.
Copied Google APKs are retained for exact comparison; the installer requires
those same APKs already installed and does not downgrade Google apps.
Private app ownership is pinned to this device's account IDs.
The existing Ostadix Android app accounts must retain their captured UIDs;
this installer does not migrate accounts after app deletion or a factory reset.
Restoration uses the included compiled artifacts. A complete rebuild from
source additionally needs the original Android SDK/build tools and Cargo
dependency cache; those development caches are not included.

The two original captured inference routes are distinct:

* Gemini Nano uses recovered factory assets and Google's installed runtime in
  the actual AICore process. Its output is used to generate Ostadix programs.
* Gemma 4 E2B uses the captured Tensor G5 compiled `.litertlm` model, LiteRT-LM
  C API and GoogleTensor dispatch library from ordinary Termux. Ostadix program
  execution uses its CPU/native language backends; it is not a claim that the
  Ostadix compiler itself runs on the TPU.

The original integration reports document successful inference and limits.
Those historical reports are not fresh validation of inference today. No new
inference request, physical reboot or full live restoration was performed to
create this snapshot.

## Privacy and repository transport

This directory contains private HTTPS credentials, local signing material and
framework configuration. Keep it private. Its directory permissions are 0700.
Git tracks the service source, custom NPU runner, packaging tools, inventory and documentation;
`payload/` and `custom-models/` are excluded to keep private assets and multi-gigabyte models out of ordinary Git
operations. A Git clone alone is incomplete: transport the entire directory or
the self-extracting export. The source repository is published privately as
[`lostadi/pixelforge`](https://github.com/lostadi/pixelforge).

The minimal ABX reader in `capture.py` follows Android's typed binary XML
format, including its unsigned-short byte-array length, documented in the
[AOSP parser source](https://android.googlesource.com/platform/frameworks/libs/modules-utils/+/refs/heads/main/java/com/android/modules/utils/BinaryXmlPullParser.java).
It reads just the package and integration settings inventory; it does not
restore Android's global package/settings databases.


</details>

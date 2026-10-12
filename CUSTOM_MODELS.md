# User-selected Huihui models on Tensor G5

The target is to run the user's chosen `huihui-ai` abliterated checkpoint on
this phone's NPU. Google-published precompiled weights are only a hardware
baseline. No Huihui NPU artifact has been built or validated here yet.

`tools/plan_huihui.py` creates an offline conversion plan and checks local
checkpoint/host metadata. It downloads nothing and executes no compiler:

```sh
python tools/plan_huihui.py \
  --repo huihui-ai/YOUR_CHOSEN_MODEL \
  --revision YOUR_EXACT_40_CHARACTER_COMMIT \
  --checkpoint /build-host/original-huihui-checkpoint \
  --output-dir /build-host/compiled-huihui-g5 \
  --save new-conversion-plan.json
```

The plan stays `uncompiled/unvalidated`. Source revisions are metadata until
checkpoint hashes are independently verified. Recognized architecture names
are an exporter preflight, not a promise of Tensor G5 compilation. The
displayed compiler argument list is a candidate recipe, not an executable
command validated against this device. The tool does not change any service.

## What is present

The deployed CPU setup already pins
`huihui-ai/Huihui-gemma-4-E2B-it-abliterated-v2` at
`2f7b088470ce94da58fc1e5319b8ed88aed685a6`, along with other Huihui families.
Its installed Q6_K GGUF is a third-party conversion, 3,845,340,768 bytes.
The inspected locations contain no original safetensors for it and no
compiled Huihui `.litertlm`. The current NPU model is the separate,
Google-published Tensor G5 Gemma artifact.

The NPU adapter does not require a `litert-community` repository: its profile
validates metadata, pinned revisions and artifact hashes. It selects the NPU
backend explicitly. A correctly converted, compatible Huihui artifact can
have Huihui provenance without substituting Google's weights. The current
Gemma-specific runtime settings, template handling and disabled thinking
still require verification for each different architecture.

The installed runtime/dispatch ZIPs contain inference libraries. Their
`build_resident.sh` builds the C host, not the model. Vendor libraries on the
phone also expose compiler entry points, including `CompileTfliteFlatbuffer2`
and `EdgeTpuCompilerCompileFlatbuffer`; no matching local API declarations or
complete Hugging Face conversion toolchain were found. Those symbols alone
do not establish a working custom LLM conversion.

## Documented conversion route

[LiteRT's custom-checkpoint exporter](https://developers.google.com/edge/litert/conversion/pytorch/genai)
accepts local Hugging Face safetensors and supports a Google NPU AOT backend.
Export support includes Gemma, Llama, Mistral and several Qwen architectures;
exporter support is not proof that all of their operations compile on G5.
Architectures absent from that exporter need additional conversion work.

The route to investigate is:

1. Pin the exact user-selected Huihui source revision and obtain its original
   checkpoint, configuration and tokenizer on the build host.
2. Export the checkpoint with static prefill/cache shapes and a suitable
   quantization recipe. Preserve the modified weights and tokenizer provenance.
3. Compile with backend `GOOGLE`, target `Tensor_G5`, and the Google Tensor SDK.
   Retain compiler diagnostics, coverage, input hashes and output hashes.
4. Compare converted responses against the original Huihui checkpoint on
   fixed tasks. Quantization and compilation can alter output quality.
5. Stage a new hashed NPU profile, then validate device inference separately:
   output, latency, driver buffers, stable engine identity, mapped dispatch
   libraries and request-correlated TPU/power evidence. Only then replace the
   active profile during an idle window.

The [Tensor SDK requirements](https://developers.google.com/edge/litert/next/tensor-sdk)
specify Linux **x86_64**, at least 16 GB RAM, and recommend 64 GB for larger
workloads. It lists Tensor G5 support and still presents beta access signup.
[Compiler guidance](https://developers.google.com/edge/tensor-sdk/tensor-faqs)
identifies a LiteRT version/backend environment switch; the
[SDK compatibility matrix](https://developers.google.com/edge/tensor-sdk/release-notes)
must be checked alongside the device's runtime versions. The current phone
is ARM64, has no installed exporter packages, about 1.6 GB free disk, and
little available RAM. It is not the documented build workstation.

The [official AOT tutorial](https://github.com/google-ai-edge/litert-samples/blob/main/samples/litert/colab/LiteRT_AOT_Compilation_Tutorial.ipynb)
installs `ai-edge-litert-sdk-google-tensor-nightly` using an independently
obtained compiler archive, selected by `GOOGLE_TENSOR_SDK_BETA`. The Python
wrapper alone does not supply the missing archive. No archive or documented
host SDK installation was found here. No access request was submitted,
account enrolled, or compiler invoked. The archive is not included in this
repository; its [SDK terms](https://developers.google.com/edge/litert/next/tensor_ml_terms)
are separate from the open-source wrappers. The device's working dispatch
2.2.0 was preserved; older generic documentation recommending 2.1.6 is not
evidence that downgrading this LLM deployment would work.

A Google maintainer's [Qwen3-0.6B G5 compilation example](https://github.com/google-ai-edge/LiteRT/issues/8446)
is evidence that the route extends beyond precompiled Gemma. It does not
validate Huihui weights. The checked exporter revision is
`91dd077a9584f28bc82f135016358e9433bdf260`; its
[API](https://github.com/google-ai-edge/litert-torch/blob/91dd077a9584f28bc82f135016358e9433bdf260/litert_torch/generative/export_hf/export.py)
and [CLI](https://github.com/google-ai-edge/litert-torch/blob/91dd077a9584f28bc82f135016358e9433bdf260/litert_torch/cli.py)
implement the legacy Google AOT path (`litert-torch export_hf`). Upstream
marks that path deprecated. Exporter pinning does not lock its nightly
dependencies or prove compatibility with this captured C API/runtime pair.

## Acceptance and model size

A successful Google-precompiled run is insufficient. Acceptance requires
an artifact derived from the pinned Huihui weights, a successful custom-model
NPU run and task quality checks. Selecting `backend=npu` or merely creating
a `.litertlm` file does not establish full graph coverage. Auxiliary CPU
operations should be recorded, and CPU fallback must not be reported as NPU
success.

For the first candidate, the already-pinned Huihui Gemma 4 E2B v2 is the
closest architecture to the working hardware baseline. This is a proposed
candidate, not a model choice made on the user's behalf. The planner accepts
the user's selected repository/revision instead.

An optimal parameter count is not established. The existing NPU engine
references about 3.18 GiB of driver buffers, and available RAM was 1.78–2.13
GiB during its short benchmark. Replacing it can release some allocations;
these measurements do not prove a larger custom model will fit. Compare
compatible Huihui candidates on correctness, context, median/p95 latency,
memory pressure and joules per successful answer. Report the original source
size, quantized compiled size and actual runtime allocation separately.

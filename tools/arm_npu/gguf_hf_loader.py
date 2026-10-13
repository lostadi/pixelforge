"""Read installed Huihui Llama GGUF weights without another checkpoint copy.

This reconstructs the *quantized* checkpoint, not the original BF16 checkpoint.
Q8_0/Q6_K dequantization is adapted from llama.cpp (MIT; see LICENSE.ggml).
The model graph still requires a separate exporter and Tensor NPU compiler.
"""
from __future__ import annotations

import dataclasses
import math
import pathlib
import re
import struct

import numpy as np


@dataclasses.dataclass(frozen=True)
class Tensor:
    name: str
    shape: tuple[int, ...]  # NumPy / HF order, reversed from GGUF dimensions.
    type_id: int
    offset: int
    nbytes: int


class GGUFWeights:
    """Skip tokenizer arrays instead of constructing a million small objects."""
    TYPES = {0: (1, 4), 1: (1, 2), 8: (32, 34), 14: (256, 210), 30: (1, 2)}

    def __init__(self, path):
        self.path = pathlib.Path(path)
        self.fields = {}
        self.tensors = {}
        with self.path.open('rb') as f:
            def scalar(fmt):
                data = f.read(struct.calcsize(fmt))
                if len(data) != struct.calcsize(fmt):
                    raise ValueError('Truncated GGUF header')
                return struct.unpack('<' + fmt, data)[0]

            def string(skip=False):
                n = scalar('Q')
                if n > self.path.stat().st_size:
                    raise ValueError('Invalid GGUF string length')
                if skip:
                    f.seek(n, 1)
                    return None
                return f.read(n).decode('utf8')

            fmts = {0:'B', 1:'b', 2:'H', 3:'h', 4:'I', 5:'i',
                    6:'f', 7:'?', 10:'Q', 11:'q', 12:'d'}

            def value(kind, skip=False):
                if kind == 8:
                    return string(skip)
                if kind == 9:
                    subtype, n = scalar('I'), scalar('Q')
                    if n > self.path.stat().st_size:
                        raise ValueError('Invalid GGUF array length')
                    if skip and subtype in fmts:
                        f.seek(n * struct.calcsize(fmts[subtype]), 1)
                        return None
                    if skip:
                        for _ in range(n):
                            value(subtype, True)
                        return None
                    return [value(subtype) for _ in range(n)]
                if kind not in fmts:
                    raise ValueError(f'Unknown GGUF field type {kind}')
                if skip:
                    f.seek(struct.calcsize(fmts[kind]), 1)
                    return None
                return scalar(fmts[kind])

            if f.read(4) != b'GGUF' or scalar('I') not in (2, 3):
                raise ValueError('Expected GGUF v2/v3')
            count, fields = scalar('Q'), scalar('Q')
            for _ in range(fields):
                key, kind = string(), scalar('I')
                skip = key.startswith('tokenizer.') and key not in {
                    'tokenizer.chat_template', 'tokenizer.ggml.bos_token_id',
                    'tokenizer.ggml.eos_token_id', 'tokenizer.ggml.padding_token_id',
                    'tokenizer.ggml.add_bos_token', 'tokenizer.ggml.add_eos_token',
                }
                data = value(kind, skip)
                if not skip:
                    self.fields[key] = data
            descriptors = []
            for _ in range(count):
                name, ndim = string(), scalar('I')
                if not 1 <= ndim <= 4:
                    raise ValueError('Invalid tensor dimensions')
                shape = tuple(reversed([scalar('Q') for _ in range(ndim)]))
                kind, offset = scalar('I'), scalar('Q')
                if kind not in self.TYPES:
                    raise ValueError(f'Unsupported GGUF tensor type {kind}: {name}')
                block, size = self.TYPES[kind]
                elements = math.prod(shape)
                if elements % block:
                    raise ValueError(f'Nonaligned quantization block: {name}')
                descriptors.append(Tensor(name, shape, kind, offset,
                                          elements // block * size))
            alignment = self.fields.get('general.alignment', 32)
            self.data_offset = (f.tell() + alignment - 1) // alignment * alignment
            file_size = self.path.stat().st_size
            for descriptor in descriptors:
                if self.data_offset + descriptor.offset + descriptor.nbytes > file_size:
                    raise ValueError(f'Truncated tensor {descriptor.name}')
                self.tensors[descriptor.name] = descriptor
        self.mapping = np.memmap(self.path, dtype=np.uint8, mode='r')

    def raw(self, name):
        tensor = self.tensors[name]
        start = self.data_offset + tensor.offset
        return self.mapping[start:start + tensor.nbytes]

    @staticmethod
    def dequantize_blocks(blocks, kind):
        if kind == 8:
            scales = blocks[:, :2].copy().view('<f2').astype(np.float32)
            values = blocks[:, 2:].view(np.int8).astype(np.float32)
            return scales * values
        if kind == 14:
            # Layout and decode copied from gguf-py Q6_K (ggml authors, MIT).
            n = blocks.shape[0]
            ql, rest = np.hsplit(blocks, [128])
            qh, rest = np.hsplit(rest, [64])
            scales, d = np.hsplit(rest, [16])
            scales = scales.view(np.int8).astype(np.float32)
            d = d.copy().view('<f2').astype(np.float32)
            d = (d * scales).reshape(n, 16, 1)
            ql = ql.reshape(n, -1, 1, 64) >> np.array([0, 4], dtype=np.uint8).reshape(1, 1, 2, 1)
            ql = (ql & np.uint8(15)).reshape(n, -1, 32)
            qh = qh.reshape(n, -1, 1, 32) >> np.array([0, 2, 4, 6], dtype=np.uint8).reshape(1, 1, 4, 1)
            qh = (qh & np.uint8(3)).reshape(n, -1, 32)
            q = (ql | (qh << np.uint8(4))).astype(np.int8) - np.int8(32)
            return (d * q.reshape(n, 16, -1).astype(np.float32)).reshape(n, 256)
        raise ValueError(f'Not a supported quantized type: {kind}')

    def numpy(self, name, dtype=np.float32, max_block_batch=8192):
        """Allocate one output tensor; bound temporary decode memory to ~8 MB."""
        tensor, raw = self.tensors[name], self.raw(name)
        if tensor.type_id in (0, 1):
            return raw.view('<f4' if tensor.type_id == 0 else '<f2').reshape(tensor.shape).astype(dtype, copy=True)
        if tensor.type_id == 30:
            integers = raw.view('<u2').astype(np.uint32) << np.uint32(16)
            return integers.view(np.float32).reshape(tensor.shape).astype(dtype, copy=False)
        block_size, byte_size = self.TYPES[tensor.type_id]
        blocks = raw.reshape(-1, byte_size)
        result = np.empty(math.prod(tensor.shape), dtype=dtype)
        for start in range(0, len(blocks), max_block_batch):
            decoded = self.dequantize_blocks(blocks[start:start + max_block_batch], tensor.type_id)
            offset = start * block_size
            result[offset:offset + decoded.size] = decoded.reshape(-1)
        return result.reshape(tensor.shape)

    def numpy_rows(self, name, start, stop, dtype=np.float32):
        """Decode a contiguous range of a matrix's rows without decoding the rest."""
        tensor = self.tensors[name]
        if len(tensor.shape) != 2 or not 0 <= start <= stop <= tensor.shape[0]:
            raise ValueError('Invalid GGUF matrix row range')
        columns = tensor.shape[1]
        block, size = self.TYPES[tensor.type_id]
        if columns % block:
            raise ValueError('Nonaligned matrix row')
        row_bytes = columns // block * size
        raw = self.raw(name)[start * row_bytes:stop * row_bytes]
        if tensor.type_id in (0, 1):
            return raw.view('<f4' if tensor.type_id == 0 else '<f2').reshape(stop-start, columns).astype(dtype, copy=True)
        if tensor.type_id == 30:
            integers = raw.view('<u2').astype(np.uint32) << np.uint32(16)
            return integers.view(np.float32).reshape(stop-start, columns).astype(dtype, copy=False)
        result = self.dequantize_blocks(raw.reshape(-1, size), tensor.type_id)
        return result.reshape(stop-start, columns).astype(dtype, copy=False)

    def llama_config(self):
        if self.fields.get('general.architecture') != 'llama':
            raise ValueError('This HF mapping only supports standard Llama architectures')
        f = self.fields
        hidden, heads = f['llama.embedding_length'], f['llama.attention.head_count']
        return dict(model_type='llama', architectures=['LlamaForCausalLM'],
                    hidden_size=hidden, intermediate_size=f['llama.feed_forward_length'],
                    num_hidden_layers=f['llama.block_count'], num_attention_heads=heads,
                    num_key_value_heads=f['llama.attention.head_count_kv'],
                    head_dim=f.get('llama.attention.key_length', hidden // heads),
                    vocab_size=self.tensors['token_embd.weight'].shape[0],
                    rms_norm_eps=f['llama.attention.layer_norm_rms_epsilon'],
                    rope_theta=f.get('llama.rope.freq_base', 10000),
                    max_position_embeddings=f['llama.context_length'],
                    tie_word_embeddings='output.weight' not in self.tensors,
                    hidden_act='silu', attention_bias=False, mlp_bias=False)

    def hf_names(self):
        config = self.llama_config()
        fixed = {'token_embd.weight':'model.embed_tokens.weight',
                 'output_norm.weight':'model.norm.weight', 'output.weight':'lm_head.weight'}
        suffixes = {'attn_q':'self_attn.q_proj', 'attn_k':'self_attn.k_proj',
                    'attn_v':'self_attn.v_proj', 'attn_output':'self_attn.o_proj',
                    'attn_norm':'input_layernorm', 'ffn_norm':'post_attention_layernorm',
                    'ffn_down':'mlp.down_proj', 'ffn_gate':'mlp.gate_proj', 'ffn_up':'mlp.up_proj'}
        for name in self.tensors:
            if name in fixed:
                yield name, fixed[name], None
                continue
            if name == 'rope_freqs.weight':
                continue  # Must supply the matching original HF rope_scaling config.
            match = re.fullmatch(r'blk\.(\d+)\.([a-z_]+)\.weight', name)
            if not match or match[2] not in suffixes:
                raise ValueError(f'Unmapped GGUF tensor: {name}')
            heads = None
            if match[2] == 'attn_q':
                heads = config['num_attention_heads']
            elif match[2] == 'attn_k':
                heads = config['num_key_value_heads']
            yield name, f'model.layers.{match[1]}.{suffixes[match[2]]}.weight', heads

    @staticmethod
    def undo_rope_permutation(weights, heads):
        """Inverse of convert_hf_to_gguf LlamaModel.permute."""
        shape = weights.shape
        return weights.reshape(heads, shape[0] // heads // 2, 2, *shape[1:]).swapaxes(1, 2).reshape(shape)

    def load_hf_model(self, config, dtype='float32', progress=None):
        """Build on torch.meta and assign each real tensor once, with no checkpoint file.

        config must include original HF RoPE scaling and token IDs where applicable.
        Converted tensors preserve the installed GGUF approximation of Huihui weights.
        """
        import torch
        from transformers import LlamaConfig, LlamaForCausalLM
        torch_dtype = getattr(torch, dtype)
        numpy_dtype = np.float16 if dtype == 'float16' else np.float32
        with torch.device('meta'):
            model = LlamaForCausalLM(LlamaConfig(**config))
        expected = dict(model.named_parameters())
        for gguf_name, hf_name, heads in self.hf_names():
            weights = self.numpy(gguf_name, dtype=numpy_dtype)
            if heads is not None:
                weights = self.undo_rope_permutation(weights, heads)
            target = expected.get(hf_name)
            if target is None or tuple(target.shape) != tuple(weights.shape):
                raise ValueError(f'HF tensor mismatch: {hf_name}')
            parent_name, leaf = hf_name.rsplit('.', 1)
            tensor = torch.from_numpy(np.ascontiguousarray(weights)).to(torch_dtype)
            model.get_submodule(parent_name)._parameters[leaf] = torch.nn.Parameter(tensor, requires_grad=False)
            if progress:
                progress(hf_name, weights.shape)
        if config.get('tie_word_embeddings'):
            model.tie_weights()
        # Meta construction also puts rotary inv_freq buffers on meta. Recreate
        # this small module on CPU using the same original HF RoPE config.
        rotary = model.model.rotary_emb
        model.model.rotary_emb = type(rotary)(config=model.config)
        unresolved = [n for n, p in model.named_parameters() if p.is_meta]
        if unresolved:
            raise ValueError(f'Unassigned model parameters: {unresolved}')
        unresolved_buffers = [n for n, p in model.named_buffers() if p.is_meta]
        if unresolved_buffers:
            raise ValueError(f'Unassigned model buffers: {unresolved_buffers}')
        return model.eval()

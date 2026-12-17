#pragma once

static const char reflectionSource[] =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "struct Input { float2 pos [[attribute(2)]]; };\n"
    "vertex float4 movePoint(Input in [[stage_in]], constant float2 &shift [[buffer(3)]]) {\n"
    "  return float4(in.pos + shift, 0.5f, 1.f); }\n"
    "fragment float4 paint(constant float4 &tint [[buffer(4)]]) { return tint; }\n"
    "fragment float4 sampleColor(texture2d<float> src [[texture(5)]], sampler s [[sampler(2)]]) {\n"
    "  return src.sample(s, float2(0.5f)); }\n"
    "kernel void sumParts(device uint *dst [[buffer(6)]], threadgroup uint *scratch [[threadgroup(0)]],\n"
    "  uint i [[thread_position_in_threadgroup]]) { scratch[i] = i;\n"
    "  threadgroup_barrier(mem_flags::mem_threadgroup); dst[i] = scratch[0] + i; }\n";

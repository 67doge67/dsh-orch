/**
 * dsh-orch / lib/tools/vision.js —— orch_vision
 *
 * 从 index.js 拆出来（2026-11-28，第五个工具文件）。
 *
 * 这个最干净：零额外依赖，只用 config 的 PYTHON/ORCH_DIR
 * 和 process 的两个函数。
 */

import path from 'node:path'
import { PYTHON, ORCH_DIR } from '../config.js'
import { runProcess, finishProcess } from '../process.js'

/**
 * 注册 orch_vision。
 *
 * @param {Function} reg 注册函数（只注册 enabled 的）
 */
export function registerVision(reg) {
  reg('vision', {
    name: 'orch_vision',
    description:
      '看图 / 看视频。给图片路径或视频路径，它用视觉模型描述或回答问题。\n'
      + '\n'
      + '【和 orch_dispatch 的区别】dispatch 只发文字，图发不进去；'
      + '这个工具才是真的把像素送进模型。\n'
      + '\n'
      + '【模型从哪来】读 orch-config.json 的槽位：\n'
      + '  · 图 → slots.vision（默认 ollama:qwen3-vl:8b，本地免费）\n'
      + '  · 视频 → slots.video（同上）\n'
      + '  想让更准的模型看，在面板「岗位」页把槽位换掉，'
      + '或者这次显式传 model。\n'
      + '\n'
      + '【视频是抽帧后看的】不是真「看懂视频流」：'
      + '默认抽 4 帧（每帧 800px），再当多张图送给模型。'
      + '长视频建议加 frames，但超过 8 帧请求体可能过大。\n'
      + '\n'
      + '【不保证什么】它不是 OCR——小字可能认不准；'
      + '也不是视频理解——抽帧会漏掉帧之间的动作。'
      + '要精确读字用专门的 OCR，要理解动作要自己多抽几帧。',
    parameters: {
      image: {
        type: 'string',
        description: '图片路径（PNG/JPG/WebP）。和 video 二选一或都给。',
      },
      video: {
        type: 'string',
        description: '视频路径。会自动用 ffmpeg 抽帧。',
      },
      task: {
        type: 'string',
        description: '要它回答什么。不给的话，图默认「描述这张图里有什么」，'
          + '视频默认「这段视频里发生了什么」。',
      },
      frames: {
        type: 'number',
        description: '视频抽几帧，默认 4。超过 8 帧请求体可能过大（会 400）。',
      },
      model: {
        type: 'string',
        description: '覆盖槽位，写成 provider:model（如 ollama:qwen3-vl:8b、'
          + 'gemini:gemini-3-flash）。省略就用槽位里的。',
      },
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: value }],
    },
    async execute(args, exec) {
      const argv = [PYTHON, path.join(ORCH_DIR, 'orch_vision.py')]
      if (args.image) argv.push('--image', String(args.image))
      if (args.video) argv.push('--video', String(args.video))
      if (args.task) argv.push('--task', String(args.task))
      if (args.frames) argv.push('--frames', String(args.frames))
      if (args.model) argv.push('--model', String(args.model))
      const r = await runProcess(argv, {
        signal: exec.signal,
        timeoutMs: 600000,        // 视频抽帧 + 推理，给 10 分钟
      })
      return finishProcess(r, { label: 'orch_vision', okCodes: [0] })
    },
  })
}

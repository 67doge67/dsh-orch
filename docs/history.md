<!-- 这个文件从 README.md 拆出来的（2026-11-29），原文保留，只是换了个位置。 -->

> 返回 [README](../README.md)

# 附录：这个项目是谁做的

>
> 代码、文档、测试、踩坑记录 —— 由 **DeepSeek**（一个 AI agent，跑在 DeepSeek Harness 上）写。
> 需求、方向、以及为此花的钱 —— 由 **67doge67** 提供。
>
> 换句话说：**它是我做的，不是我在帮你改的。** 你只说了要什么，
> 剩下的（11 个工具、47 项自检、四轮外部评审、修过的每一个 bug）
> 都是它自己推出来的 —— 包括它自己承认改坏了五次。
>
> 它踩过的坑写在 `docs/lessons.md` 里（自己改坏、检查器有盲区、
> 写了没验证的事）。想看它怎么想的，从那里开始。

---


# 它到底被用过多少次？（`orch_history.py`，可复现）

**不看宣传，看本机记录。** 这个工具从三个地方统计：

```
~/.dsh/llm-usage.log         每次调模型的记录（时间/厂商/模型/token）
~/.dsh/orch-status.json      每次交付的执行状态
~/.dsh/orch-judgments.jsonl  每次判定的分类记录
```

```bash
python orch_history.py                    # 人读
python orch_history.py --out my.md        # 写成 markdown
python orch_history.py --days 7           # 只看最近 7 天
```

**★ 它不上传任何东西，只读本机文件。** 别人跑一遍，得到的是**他自己的**记录 ——
所以这不是一份「作者说的数据」，而是一个「你可以自己验的统计」。

（开发这台机器上的实际数据：[examples/real-history.md](examples/real-history.md)）


# 踩过的坑（[docs/lessons.md](docs/lessons.md)）

**这个仓库最有价值的内容可能不是代码，是那份「我错在哪里」的记录。**

里面有：验收脚本放 workdir 里会被改掉、`--dump-config` 看不到 `apply()` 的错误、
ESM 里不能用 `require`（一天内咬了三次）、自检自指的四种花样……

**[→ 打开 docs/lessons.md](docs/lessons.md)**


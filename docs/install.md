<!-- 这个文件从 README.md 拆出来的（2026-11-29），原文保留，只是换了个位置。 -->

> 返回 [README](../README.md)

# 安装

**一条命令：**

```bash
cd <插件目录>
python orch_setup.py --install
```

它做的事只有一件：在 DSH profile 的 `node_modules` 下建一个指向本插件的链接
（Windows 用 junction，Linux/macOS 用软链）。**不碰凭据、不改配置、不动任何已有文件。**

### 先看看会怎么装（默认只检查不改动）

```bash
python orch_setup.py
```

输出长这样：

```
══════════════════════════════════════════════════════════════════
 dsh-orch 环境检测
══════════════════════════════════════════════════════════════════
  插件目录: /path/to/dsh-orch

─ 1. 运行环境 ────────────────────────────────────────────────
  [OK]   Python 3.13.0
  [OK]   PyYAML 可用
  [OK]   python/ 目录完整  22 个脚本

─ 2. DSH ────────────────────────────────────────────────────
  [OK]   DSH 目录  ~/.dsh
  [OK]   llm_chat.py 在  ~/.dsh/tools/llm_chat.py
  [OK]   发现 1 个 profile  default

─ 3. 安装状态 ────────────────────────────────────────────────
  [!!]   还没装
         → 跑：python orch_setup.py --install

─ 4. 配置 ────────────────────────────────────────────────────
  [!!]   配置文件还没生成
         → 第一次调用 orch 工具时会自动生成
```

**它会告诉你是谁的问题、怎么修**，不用你猜。

### 装完

### 装完先验一下（别急着重启）

```bash
python orch_live.py
```

它验三层：

```
① 安装链路
   · node_modules 里有 junction
   · dsh.profile.bundles 里有登记
   （只做 junction 不写 bundles = 插件不加载，工具一个都不出现）

② 模块真能加载
   · 真的 import 插件、跑 apply()
   · 断言 11 个工具都注册、每个都有合法 output
   （output 缺失会让 DSH throw，前面注册的一起回滚 → 全灭）

③ 启动日志
   · boot.log 里没有 dsh-orch 的错误
```

**全过再去重启 DSH。** 没全过它会告诉你是哪一层、怎么修。

**为什么这步不是「多一层保险」，而是必须做的：**

三套静态自检（契约测试 / 体检 / 端到端）全绿、但装进 DSH 后**一个工具都没有**的情况真的发生过。
原因是三个工具漏了 `output` 字段 —— DSH 强制要求它，缺了会 throw，
而前面注册的一起回滚，cordis 把异常吞掉，用户在界面上看到的就是「什么都没有」。

静态检查看不出这个（它们用假 ctx 调 register，不检查 output）。
`orch_live.py` 第 ② 层真的跑 apply()，能抓到。

---

重启 DSH，然后问它：

> 列出你能用的 orch 工具

应该看到 11 个（dispatch / review / check / pipeline / agent /
many / models / gate / route / deliver / vision）。

### 卸载

```bash
python orch_setup.py --uninstall
```

只删它建的那个链接，配置文件（`~/.dsh/orch-config.json`）保留着。

### 装到别的 profile

```bash
python orch_setup.py --install --profile web
```

### 为什么不是「改 profile 的 yml」

DSH 会扫描 `node_modules` 里带 `dsh.bundle.patch` 的包，自动加载它的 patch。
所以**不需要**手动往 `cordis.patch.yml` 加行 —— 加了反而可能重复。

### 手动装（脚本跑不了时）

```powershell
# Windows
$nm = "$env:USERPROFILE\.dsh\profiles\desktop\node_modules"
New-Item -ItemType Directory -Force -Path $nm | Out-Null
cmd /c mklink /J "$nm\dsh-orch" "<插件目录绝对路径>"
```

```bash
# Linux / macOS
mkdir -p ~/.dsh/profiles/desktop/node_modules
ln -s /path/to/dsh-orch ~/.dsh/profiles/desktop/node_modules/dsh-orch
```


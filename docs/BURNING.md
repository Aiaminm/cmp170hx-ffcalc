# FF 熔丝烧写操作规程

> English: [BURNING_en.md](BURNING_en.md)（章节与本文件一一对应；README 的英文版见 [../README_en.md](../README_en.md)）

熔丝烧写**物理不可逆**，错误目标值最坏导致整卡报废。本文件是 `python -m ffcalc.burntool` 的执行依据：寄存器与命令值、写窗口判据、断言顺序、锁死恢复、熔丝与运行时状态的边界。所有数值均为本仓库在自己卡上读出的实测值；未实测的项目在标题或正文中明确标注，不作为依据。

> 三道闸缺一不可：`ffcalc verify`（UUID / fingerprint / 回放）、burntool 的离线核验（行占用、old 值、重编码、FF 范围）、烧写现场逐行回读对快照。任何一道不满足即停止，不允许绕过。

> **计算核心与存储堆：不要开出厂标为坏的模块。** `*_DEFECTIVE` 是硅片结论、住在出厂硬行，FF 记录改不到；清掉这些 GPC/TPC/PES/FBP 的 disable 位得不到算力与显存，实测会把熔丝宏带进半完成状态——每次上电都停在同一条 `CMD_SENSE`，卡起不来也烧不动，且未必有带内退路（§13）。

## 1. 熔丝阵列地址空间

| 行区间 | 性质 |
|---|---|
| 0–221 | 出厂 OTP（硬行）。只读，**禁止写入**；`*_DEFECTIVE` 掩码在这一区，FF 记录寻不到它（见 README「硬行与 RIR」与 `ffcalc/hardrows.py`） |
| 222–487 | FF 池（266 行），烧写计划唯一允许使用的区间 |
| 488–507 | IFF 窗口（易失，冷启动失效） |
| 508–511 | 未使用 |
| 宏：RIR | 物理独立的 8 行 × 每行 2 条 16-bit 记录；读它要把 `FUSEDEBUG(0x820060)` 的 bit1 置 1（该位是写操作）。本仓库不读不写，只解码外部读数（`ffcalc/rir.py`） |

- 上界来源：卡自己上报 `IFF_RECORD(0x820050) = 0x01fb01e8` → start `0x1e8`=488、last `0x1fb`=507。FF 池到 `IFF_ROW_MIN - 1` = 487 为止，不是估值。
- `ffmacro.program_row()` 对行号做硬断言，区间外的行一律拒绝；这层保护独立于计划生成器。
- 禁止写入清单：行 0 与行 1。外部报告称对这两行写全 1 会使融合控制器永久锁死；该后果不去验证，规则按禁止执行，代码层同样拒绝。
- 熔丝只能 0→1。同一链内后写的记录覆盖先写的记录，因此新记录必须追加在该卡最后一条已烧行之后。
- 硬行的"每行都有等值副本"不完全成立：实测三块 die 都有同样的 21 行两份不等值（18、48–80 偶数、84、86、94），而 `CRC_STATUS` 仍为 `0x55`，说明这些字不跨副本比对。`hardrows.factory_words()` 取偶数行副本（本仓库 8 GB 卡的 row18/row19 仅差 bit8，正是该卡出厂 RIR 记录 `0x0923` 补的那个位）；`hardrows.copy_mismatches()` 把它作为快照事实报出，`defmap` 打印。求解出的字段都不落在这 21 行内。
- 快照 `cards/*.json` 的行号键落盘为 3 位补零十进制（`"000"`–`"511"`）。落盘的 `json.dumps(..., sort_keys=True)` 按字典序排字符串键，不补零就会把 2 排在 199 之后、11 排在 100 之后，逐行核对快照的人读到的是与卡无关的顺序；补零后字典序就是行号序。读取端兼容不补零十进制、`0x` 十六进制键（存量快照不必重采），下次 `mergeff` 就地改写成新形状；裸数字一律按十进制，故 `010` 是第 10 行而非八进制 8。`burntool burn/swiff --rows` 与 `gen`/`report` 的 `--set k=值` 用同一语法，照抄快照里的键与值即可；`--set fbp_disable=0840` 因此是十进制 840 而不是 `0x840`，`--set fbp_disable=0b100` 会被 `FAIL` 拦下（旧版在那里是 `int(v, 0)`：前者抛 traceback，后者被当成合法值）。

## 2. FF 记录格式

```
bits[4:0]  = chain        bits[5] = 0 (FF)
bits[15:6] = 16-bit 块号   bits[31:16] = 块的新值
```

例：`0x0fe805c1` = chain1 / block23 / data `0x0fe8`。记录写的是**整个 16-bit 块**，所以一条记录的行代价取决于本轮是否本来就要重写该块。

## 3. 寄存器（实测值）

| 寄存器 | BAR0 偏移 | 健康态读数 / 说明 |
|---|---|---|
| `FUSECTRL` | `0x820000` | 命令/状态。状态 = bits[20:16]，IDLE=4（`0xE0040000`）；命令 = 低 5 位直写。宏停在半完成状态时它不落到 `0xBADFxxxx` 而是停在 `0`（state=0，既非 IDLE 也非锁死标记），见 §13 |
| `FUSEADDR` | `0x820004` | 行号锁存；读写行之前写入，结束后恢复原值 |
| `FUSEDATA` | `0x820008` | **只读**数据口；向它写记录会静默丢失 |
| `FUSEWDATA` | `0x82000c` | 记录写入口，PROGRAM 之前写这里 |
| `IFF_RECORD` | `0x820050` | `0x01fb01e8`：IFF 窗口 488–507 |
| `EN_SW_OVERRIDE` | `0x820040` | 0（出厂）；`CTRL_OPT_*` floorsweep 覆盖路的总开关 |
| `FUSEDEBUG` | `0x820060` | 必须为 0。bit1 = RWL，文献记为 RIR 宏选择位（为 1 时读到的行是 RIR 的 8 行而非主阵列；该后果本仓库未复现，判据按整字必须为 0 执行）。置这一位是**写**操作，故 words 通道不读 RIR |
| `FUSE_DEBUGCTRL_PLM` | `0x820054` | 外部报告称 `0xff`；本 bench 读 `0x33`。`FUSEDEBUG` 的 PLM 影子（只影响写权限，不改 bit1 的"必须为 0"判据），故仅作信息，不参与任何判据 |
| `CRC_STATUS` | `0x820070` | `0x55` = 链 CRC 健康；烧写后仍为 `0x55`，CRC 由控制器自动重算 |
| `EFP_STATUS` | `0x820078` | 1。控制行派生、`DSOV=0` 也无法 shadow 的字（外部拆解），唯一把它带回 1 的命令是 `CMD_SENSE` |
| `DIS_PROGRAM` | `0x82007c` | 0；为 1 表示编程被禁止 |
| `DSOV_STATUS` | `0x820084` | 写窗口内 = 0；驱动在场时 = 1（同一字在 floorsweep 文献里叫 `FUSE_DIS_SW_OVR`） |
| `IFF_SW_FUSING` | `0x820088` | 写 1 使一条 IFF 记录在本次启动生效 |
| `PLM_FUSE_WDATA` | `0x8200f4` | `0xffffffff` = `FUSEWDATA` 通路已放开；未放开时写入被丢弃 |
| `PRIV_MASK` | `0x8200fc` | `0xffffffff` = 权限放开（含 SBFE PLM）；不满即为近失状态，不构成可用窗口 |
| `SBFE_SHADOW` | `0x821108` | 授权影子位，`DSOV=0` 时可写，写 0 = 授权烧写；冷启动恢复为 1 |
| `WDATA_WR_SECURE` | `0x82048c` | 写 0 → `PLM_FUSE_WDATA` 自动读 `0xffffffff`。直接写 PLM 无效 |
| `MAGIC_BITS_D` | `0x820520` | `0x14680000`（CMP 170HX）：PCIe **能力宣告**字，不代表实际速率 |

| 命令（`FUSECTRL` 低 5 位） | 值 | 行为 |
|---|---|---|
| `CMD_READ` | 1 | 读 `FUSEDATA`；未烧行读 `0x00000000` |
| `CMD_PROGRAM` | 2 | 烧一条记录；瞬时状态 `0xE00C0000`（state=3），随后回 IDLE |
| `CMD_SENSE` | 3 | 重新解析 OTP→影子，保留 DSOV；冷启动或 PEX_RST 之后第一步执行。整条 sense/latch（含 floorsweep）一起重新锁存，不是只刷新目标影子字 |

`PEX_RST`（冷启动或平台复位脉冲）使卡重新解析 FF 记录，效果等同完整冷启动，是烧写后免断电的复核手段。

## 4. 写窗口判据

未授权状态（任何卡、任何时刻都可安全检查，对应 `ffmacro.window_problems()`）：

```
FUSECTRL idle ∧ ¬poisoned ∧ FUSEDEBUG = 0 ∧ CRC_STATUS = 0x55 ∧ EFP_STATUS = 1
∧ DIS_PROGRAM = 0 ∧ DSOV = 0 ∧ PRIV_MASK = 0xffffffff
```

授权状态（允许 `CMD_PROGRAM`，对应 `ffmacro.armed_problems()`，在上面基础上追加）：

```
∧ SBFE_SHADOW = 0 ∧ WDATA_WR_SECURE = 0 ∧ PLM_FUSE_WDATA = 0xffffffff
```

判据是纯读的，只覆盖"入口状态合法"，不覆盖"宏能走完 sense/latch"：`CMD_READ` 不触发 sense/latch，全部行读得出来不等于 `CMD_SENSE` 能过（§13）。

`DSOV = 0` 单独不构成写窗口：清掉 DSOV 而 `PRIV_MASK` 未放开的近失状态下写入会被丢弃，必须连同权限位一起判定。烧写只允许在卡**从未被 PCIe 枚举**时进行（VFI/glitch 上电 + PEX_RST 脉冲，驱动未绑定）；已被枚举过的卡必须整机断电（不是 warm reboot）回到该状态。

## 5. 烧写流程

`burntool burn` 强制以下顺序，任一步失败即中止且不写卡：

1. **计划自身不得报告缺口**。`gen` 会把「这份快照没能问到的字段族」写进计划文件的 `incomplete` 列表（目前只有 RECONFIG，§14）。下面每一步都只判断已经存在的记录：从没生成的行，`sim` 与 `verify` 看不见——2026-12-03 一份由 RECONFIG 未读的快照生成的 9 条计划，`sim`/`verify` 都是 rc=0，而它比该卡自身读数应得的记录少 2 条。`--allow-incomplete` 明确允许烧这种文件，并在日志里打印 `NOTICE` 说明是按请求执行。`--skip tpc_reconfig` 或收窄的 `--only` 是操作者自己选定的范围，不算缺口；没有这个键的旧计划文件也不因此被拒。
2. **回显计划自带的 `warnings`**。计划含身份改写时额外打印 `NOTICE`：冷启动后卡自认 A100，后续欠一次 vBIOS 刷写，平台 POST 失败只能离线刷 SPI。
3. **离线核验**（不碰卡）：`simulate(plan, dump)` 必须 0 错误——记录重编码、行占用、`old` 与快照回放一致、目标行空白、行号在 FF 池内。输入文件本身必须可解析；计划缺 `burn` 或快照任一行非法（行号越界、值超 32 位、同一行两个值、JSON 不完整）即 `REFUSED`，且文件未被修改。行号键的写法不影响判定：`"010"`、`"10"`、`"0xa"` 都是第 10 行，同一行的两种拼法读出不同值即算「同一行两个值」。
4. **`YES` 确认**，位于警告与离线核验之后。
5. **窗口判据**（§4 未授权状态）复检，控制器不得处于锁死。
6. **`CMD_SENSE`**，完成后 `DSOV` 仍必须为 0、`FUSECTRL` 必须回 IDLE；宏未走完时以 rc=3 中止（§7、§13）。
7. **现场逐行对快照**：计划涉及的每一行 `CMD_READ` 回读必须与 `dump["ff_rows"]` 一致。快照的行号键按行号升序落盘（§1），照着文件从上往下读就是按行号读。
8. **`arm`**：写 `SBFE_SHADOW=0`、`WDATA_WR_SECURE=0`，断言 §4 授权状态全部成立。
9. **逐条 `program_row`**：断言已授权 → 目标行读 0 → 锁行校验 → 写 `FUSEWDATA` → `CMD_PROGRAM` → 等 IDLE（≤10 s）→ 回读必须等于记录值。目标行已恰好等于该记录值（上次中断已烧成）时原样跳过，因此中断后重跑同一计划是安全的。
10. **收尾**：再读一次状态（`CRC_STATUS` 应仍 `0x55`），冷启动，重跑 `scripts/ffscan.sh`：defective 指纹不变（SBFE 位翻为 1 属预期），剩余计划应显著缩短或为空。每轮烧写后旧计划作废。

首次执行建议用 `--rows <单行>` 单条试烧（例如 `fbp_disable` 那条），确认 PROGRAM 行为与 CRC 自补之后再上全量。

## 6. 预演：`burntool swiff`

把计划的记录写进 IFF 窗口而不是烧进 FF 池，冷启动即全部消失；不发 `CMD_PROGRAM`，不消耗任何熔丝单元。窗口要求与 `burn` 相同（§4），窗口按 `IFF_RECORD` 读取，每条记录占一行，工厂卡为 488–507 共 20 行，超出该行数的计划必须分批。

**实测：这条路径在本台架的卡上不生效，预演不出真烧之后的行为。** 窗口内应用记录之后，窗口行的回读、`IFF_SW_FUSING`、`STATUS_OPT_*` 都不动，记录位写 1 与写 0 一样；影子那一侧连"把当轮活着的分区关掉一个"这种安全方向也不跟随。是窗口写没进阵列、还是 sense/latch 不读易失层，未证实；能确定的是行为问题只有 `CMD_PROGRAM` 能回答。两个附带事实：窗口那 20 行在两次上电之间读到不同的值，回读不证明锁存内容；`EN_SW_OVERRIDE` 保持 1 到冷启动（§11），别拿应用后的影子读数当基线。

## 7. 控制器锁死与恢复

任何命令失败后 `FUSECTRL` 停在 `0xBADFxxxx`（state=31），控制器不再应答任何 BAR0 读。处置：

1. 看到 `0xBADF` 前缀立即停止一切读操作；
2. 整机断电冷启动；
3. 重新进入窗口后先发 `CMD_SENSE`，确认 `FUSEDEBUG=0`、`CRC_STATUS=0x55`，再评估是否继续；
4. 锁死未清除前不得重试 `CMD_PROGRAM`。

`burntool` 在每一步检测锁死并以 rc=3 中止，消息中给出上述指引。断点续烧安全：已达目标值的行会被跳过。

第二类停法：`FUSECTRL` 停在 `0`（state=0）而不是 `0xBADFxxxx`，`EFP_STATUS` 已为 1 而状态字不再更新——宏停在半完成。这种读数不在 `0xBADF` 前缀里，处置相同：停止读、彻底断电、重新进窗口先 `CMD_SENSE` 再评估（成因见 §13）。

断电只清除这个状态，不消除成因。FF 内容不变时，下一次上电的 `CMD_SENSE` 停在同一处：每上电一次就作废一次窗口，而 `CMD_SENSE` 是每上电必经动作，绕不开。这种锁死没有稳定的带内退路，§13 记录的出口是本卡恰好有一份能通过该步的低一档 vBIOS。

## 8. 熔丝决定的量与运行时决定的量

FF 记录决定资源集合，运行时寄存器决定本启动的实际状态。两者不可互相推断：熔丝全开的卡仍可能以节流、无 ECC 的状态起来。

| 由 FF 记录决定（持久） | 由运行时寄存器决定（每次启动由主机侧解锁程序重写，断电/FLR 回到出厂值） |
|---|---|
| FBP/FBPA/FBIO/GPC/TPC/PES/ROP-L2 可用集合、NVLink、SYS_PIPE、媒体引擎 floorsweep、PCIe Gen3/Gen4 位、熔丝 device id、计算块速率档的融合值（`ss_*`，见本节末） | 计算块速率档的**有效值**（易失覆盖压住熔丝那一半）、ECC 开关、显存几何映射、行重映射 |

实测读数（两张 80 GiB 潜力的卡，驱动在场、空闲）：

| 项 | 寄存器与读数 | 含义 |
|---|---|---|
| 计算速率是否满速 | 未烧也未加覆盖的卡读 `0x016db6ed`（另一台机器的四张卡，含三张未解锁 CMP，与社区节流态值逐位相同）；解锁卡读 `0x00000000`；本卡烧掉本节末那两条记录、无覆盖冷启动读 `0x00000040` | feature-override 岛的读出字，每个节流字段一位。FP64 那一位是 **bit6（`0x40`）**，本节上一版记的 bit13 是错的。八个速率位各自的位号未定（受控实验要在写窗口内做）。八个 `ss_*` 才是速率的直接判据，本字要掩掉 bit6 才等于"速率无节流" |
| 速率覆盖来源 | `feat_ovr_sm_spd_0(0x82381c)`、`_1(0x823820)` | 易失，每启动由主机侧解锁程序写入。判据是每 4 位一组的 **bit3 = 该字段覆盖使能**：`0x88888888` / `0x00000008` = 9 个字段全部被覆盖；未加覆盖的卡读 `0x73045046` / `0x00000007`，9 个使能位全 0（值位是残值，随上电而变：本卡一次无覆盖上电读 `0x13204046` / `0x00000002`），此时跑的就是熔丝档位。这一条比 `FEAT_READOUT_1` 更直接回答"当前速率由哪一层决定"。免驱 userspace 在 `DSOV=1` 下写不动这两个字（`arm()` 也以 `DSOV=1` 拒绝），拿它做受控实验得在写窗口内 |
| 融合速率档 | `ss_ffma(0x82059c)`、`ss_fmla16`/`ss_fmla32`/`ss_imla0..4` 均读 `0x5`；`ss_dp(0x820224)=0x1`（七块 die 一致） | 社区地址表把 `0x5` 标为 1/32 档。该节流值由 FF 记录承载（见本节末"速率档是两层字"）：加了覆盖的卡读 0 节流位、没加覆盖的卡读 `0x016db6ed`，两层同时成立。本卡行 335/336 烧后、无覆盖冷启动：八字段读 `0x0`，`ss_dp` 仍 `0x1`。`CMD_SENSE` 不刷新这批字，烧完在本启动内看不到效果 |
| ECC | `OPT_ECC_EN(0x820228)=0x0`、`ECC_CTRL(0x9a0470)=0x41`、SRAM 覆盖 `0x00999999/0x003ffebf/0x0000000f` | 熔丝未开 ECC；`0x41` 置 bit0（MASTER_EN）与 bit6（SIDEBAND_EN）。`nvidia-smi -q -d ECC` 报 `ECC Mode: Enabled` 且容量仍为 81920 MiB，即侧带 ECC 不占主存。以上为本启动的运行时状态，与熔丝无关 |
| 显存几何 | `FBPA_CFG1(0x9a0204)=0x02779000`、`MMU_LMR(0x100ce0)=0x0000028B`、`CSTATUS_RAMAMOUNT(0x9a020c)=0x1000` | 与 80 GiB 映射一致的读数（`0x28B` 为该映射的 `LOCAL_MEMORY_RANGE` 值）。驱动内 FLR（例如 `nvidia-smi -mig 1`）会把它打回出厂 8192 MiB |
| GSP 固件启动 | `GFW_BOOT(0x118234)=0x3FF` | 全部步骤完成 |
| PCIe 通道 | `OPT_PCIE_LANE_DISABLE(0x820394)=0`、`OPT_PCIE_LANE_DEFECTIVE(0x8205e4)=0` | 没有通道被熔丝或硅片限制；实际训练宽度由插槽与 BIOS 决定（`lspci LnkSta`） |
| HBM 时钟 | `HBM_PLL_COEFF(0x98bc98)`：有负载时 `0x00014001`（27 MHz × 64 = 1728 MHz）、空闲时 `0x00011401`（× 20 = 540 MHz） | 该字随负载变化，是 HBM 调频，不反映熔丝状态；主机侧驱动打印的 `busy_coeff=0x14001` 与此一致 |
| PLM | `feat_ovr_plm(0x823804)=0xffffffff`、`hbm_pll_plm(0x9a3c7c)=0xffffffdf` | 解锁程序打开的权限位 |
| 行重映射 | `feat_ovr_row_remap(0x823824)=0`；`nvidia-smi -q -d ECC` 报 `Remapped Rows: N/A` | 该两卡不呈现行重映射计数（无重映射存储可查） |

`ffcalc report` 的 `[Runtime state (BAR0, this boot)]` 段输出以上内容；快照中缺这些字时该项显示 `not read`，不会用 0 代替。

### 速率档是两层字（更正本节上一版的结论）

上一版这里写的是"FF 池不承载这些字"。错了，那是只读寄存器、没有回放行的结果。回放七块 die 的 chain-2 块流（位号 = `blk*16 + n`，即 §9 用的那套）之后：

- **字段位置**：`blk78` 的出厂记录在七块 die 上都是 `0xDB6D`。从 `blk78[0]` 起按 3-bit 连续切，`blk78[15:0]` + `blk79[7:0]` 正好 8 个字段：本仓库三块 die 是 `0x6DB6`/`0x9CB6`/`0x6DB6`，另一台机器四块 die 的 `blk79` 是 `0x94B6`、`0xA6xx`、`0xAFxx`、`0xD5xx`——高字节各不相同，低字节连同 `blk78` 逐位相同，`0x94B6DB6D` 这类拼接值解出来都是 `5,5,5,5,5,5,5,5` 后面才脱离。七块 die 的寄存器侧也一致：八条 `ss_ffma`/`ss_fmla16`/`ss_fmla32`/`ss_imla0..4` 全 `0x5`。字段跨 `blk78`/`blk79` 边界，所以按块中心切 3-bit 会看成"5 个字段加一个多余的 bit15"。
- **与外部报告一致**：外部那份转换报告的两条速率档记录覆盖的就是这段——`0x00001382` 把 chain2 `blk78` 整块清零（该块全部位都在字段区内），`0x2E0013C2` 清 chain2 `blk79` 的低字节、保留那颗 die 的高字节 `0x2E`。因此不能照抄 `0x2E00`：按卡目标是 `blk79 = 现值 & 0xFF00`，本仓库三块 die 分别是 `0x6D0013C2`、`0x9C0013C2`、`0x6D0013C2`，另一台那张是 `0x940013C2`。
- **判据要拆成两句，别当一句用。** ① `FEAT_READOUT_1 != 0`（或 `feat_ovr_sm_spd_0/1` 的九个覆盖使能位全 0）只证明"当前没有覆盖在生效、跑的是熔丝档位"。② "限速就装在这两块里"是另一件事，靠的是上面那段位解码加七块 die 的一致性，不是靠①。只看①就动手，等于把两个断言当成了一个。
- **第 9 档 FP64 不在 FF 池里。** `ss_dp = 0x1`，而 `OPT_SM_SPEED_SELECT_DP_CONTROL` 的 undo 位在 column fuse（物理行 6/7 bit27），FF 记录够不到（窗口里 `blk81[10:8]` 那处读数相同是巧合，别照此加记录）。七块 die 的行 6/7 都是 `0x86500003`：bit27 = 0，与"FP64 仍限速"自洽——但自洽不等于证实，该位的真实语义只有烧一次才知道。所以 FP64 满速的可行路径只有一条：主机侧易失覆盖（`SS1` 的 dp 位）。硬行那一侧不是"贵一点"，是在本 SKU 上入口就是堵的：FF 记录按 `(chain, block)` 寻址，硬行压根不在该地址空间里；能替换硬行读数的 RIR 本卡读出来 16 槽全满（§12）；外部表另说的"column fuse 直写"（同样机制、目标列行、置 undo 位）寻址形式、门控与写错后果都没落定，而本仓库的硬行策略是禁止写入（不可回退，外部记录的那四次卡起不来全是这一类写入）。
- **行代价**：last-write-wins，一条新行盖掉出厂那份，`blk78` + `blk79` 共 2 行，与 §9 的引擎位同一轮写入最省行（引擎位在 chain1，这两条在 chain2，互不重叠）。FP64 不在本次改动范围内。
- **入口（本仓库）**：这两条记录在默认计划里——`gen dump.json` 就带上它们，`sim`/`verify` 照常核验；`--set rate_select=HEX` 指定别的值，`--skip rate_select` 整族退出（计划会就此警告）。原因见本节末：这两位是主机侧那次易失覆盖的另一半，而那次覆盖每启动都带前提条件，与是否换身份无关。`rate_select` 是 chain2 从 `blk78[0]` 起的 24 位字段，字段宽度本身就是屏蔽值，所以 `blk79` 的高字节自动保留——按卡差异由代码处理，不靠人抄。
- **已实烧：本卡 2 行（行 335 = `0x00001382`、行 336 = `0x6d0013c2`，`gen --set rate_select=0x0`）。** 无覆盖冷启动的判决读数：八个 `ss_*` 全 `0x0`（烧前 `0x5`）、`feat_ovr_sm_spd_0/1` 的九个覆盖使能位全 0、`FEAT_READOUT_1` 读 `0x00000040`。生效的档位与解锁程序每启动强写的那个（`0x88888888`/`0x8`，值位 0）同值，所以这两行得到的是"不再依赖主机侧那一步"；身份没动（仍是 `0x20c2`），在跑解锁程序的机器上它不是额外提速。**未测**：GEMM 与带覆盖同速；八个速率位各自的位号。`burntool swiff` 那条预演对本卡不生效（§6），这两条只能直烧。
- **这两位本来就属于这张卡，所以进默认范围**：覆盖那一半有连带条件——`feat_ovr_sm_spd_0/1`、`feat_ovr_plm`、CFG1/LMR、SM RECONFIG 与 ECC 使能的写入在主机侧解锁程序里按 PCI device id `0x20C2`/`0x2082` 命中（见 §10；CFG1/LMR 那一步撤掉不影响显存容量，两张卡实测 81920 MiB）。所以只要那一步没发生——没跑解锁程序，或 devId 不在门槛之内——八个选择子就重新生效，而它们在这七块 die 上都是 1/32 那一档。今天 CMP 身份让那一步还在发生，因此烧这两行测不出速度差别，得到的是"不再有任何一次启动依赖那一步"这个状态。换身份只是给这件事定了日期：门槛不再命中，第一次冷启动就是那次启动，所以一份改了身份却没带这两行的计划要承担这个后果（`--skip rate_select` 就是这个形态，计划会警告）。

## 9. 计划包含媒体引擎位（默认在内，`--no-mig` 退出）

chain1 的三个 floorsweep 位段——`blk8[15:11]`（5 × NVDEC）、`blk9[2]`、`blk23[3]`（NVJPG0 + OFA0）——在默认计划里；`--no-mig`（或 `MIG=0`）把它们拿掉，`--mig` 仍可显式写出。烧写动作与其他记录完全相同，§1–§7 规则一条不漏。放在默认里是因为同一轮做比后补便宜：同一批位在同轮里搭车重写块，实测 1 行，事后补烧 3 行，且少付一次开窗口成本（见 §12 与 README「计划范围」）。

- **位段归属**：`bit146` 与 `bit371` 与 `{OPT_NVJPG_DISABLE(0x820370), OPT_OFA_DISABLE(0x8202d8)}` 的对应关系尚未分离，因此成对清除。
- **零缺陷自证**：这三个引擎没有 `*_DEFECTIVE` 寄存器，硬件计算 `STATUS_OPT_* = OPT_DISABLE | OPT_DEFECTIVE`，故 `STATUS_OPT == OPT_DISABLE` 即零缺陷证据。实测：`nvdec_disable/status_nvdec = 0x1f/0x1f`、`nvjpg_disable/status_nvjpg = 0x1/0x1`、`ofa_disable/status_ofa = 0x1/0x1`，SYS_PIPE `0x8203a4/0x820e30` 均为 0 且 `sys_pipe_defective = 0`。计划只有在快照读到这四对字时才会为相应位出行，缺字即跳过并警告；`--set` 不能绕过。
- **行代价**：本轮本来就要重写 `blk8`/`blk23` 时（新卡走默认计划）新增 1 行（承载 `blk9[2]`）；能力记录已烧完的卡三个位段各占一行，共 3 行。`gen` 打印该卡本轮的真实数字，`--no-mig` 时这份代价为零。
- **烧后校验**：四个 `STATUS_OPT_*` 应读 0。任一仍非 0 表示该单元物理缺陷，不是烧写失败（FF 层回读等于新值即可），不得补烧。
- `0x820c04` / `0x820c08`（DISPLAY / DISP_HEAD，chain1 bit 78..82）保持原样：GA100 无显示输出，清除它们没有收益。
- **MIG 模式**：`nvidia-smi -mig 1/-mig 0` 触发驱动内 FLR，会把易失的 `FBPA_CFG1` / `LOCAL_MEMORY_RANGE` 打回出厂 8192 MiB，已在世的 slice 缩为 `1g.1gb`，因此切换 MIG 模式后必须重启，让主机侧解锁程序先恢复满容量几何。清 `sys_pipe_disable` 之后 `mig -lgip` 才出全套 profile 是外部报告的功能侧结论，本仓库未做 MIG 功能验证；本仓库确认的是该位段位置与 `SYS_PIPE` 的 `STATUS == OPT == 0`、`sys_pipe_defective = 0`。

## 10. 计划包含身份改写（`--a100`）

`gen --a100` 追加 chain2 blk37（DEVIDA）= `0x416a`（`0x20B5 << 1`）即记录 `0x416A0942`、blk38（DEVIDB，VF id）= `0x41ea`（`0x20F5 << 1`）即记录 `0x41EA0982`，并把 `MAGIC_BITS_D` 整字写成 `0x00200000`（按卡现值涉及 blk45/46/47 中真正变化的块）。

- `MAGIC_BITS_D` 是能力宣告字而非速率寄存器，且不是启动门槛；清 bit25 即宣告 Gen4（默认计划已清，本仓库卡整字未动时 Gen4 训练通过）。整字改写是本仓库的判断，`0x00200000` 无实测来源，可用 `--a100 --skip magic_d` 退出，或 `--set magic_d=HEX` 写入自己读到的真值。
- 启动门槛比较的是**熔丝 device id**与 VBIOS device id，因此改完熔丝必须刷对应 A100 80GB PCIe vBIOS，ROM 无需修改。先刷 ROM 而熔丝仍为 `0x20C2` 会被拒。
- **DEVIDA 与 DEVIDB 必须同一轮烧完。** 打开一次烧写窗口的成本（台架时序、上电时机）远高于多写一条记录，把两半分到两轮会把同一个成本付两次；而只烧一半会留下两份 id 不一致、门槛读哪一份无文档可依的状态，那种状态下卡起不来。这是本仓库刻意把 `--a100` 默认设成同轮写两条的原因，`--skip` 中其一会触发计划警告。
- 平台必须给出 128 GB 的 64-bit prefetchable BAR1：`Above 4G Decoding` 开、`CSM` 关、`Re-Size BAR` 开、`MMIO High Size ≥ 128G`。平台支持 BAR1 协商时可下降到平台支持的最大值（BAR1 大小是一组离散档位，主机也支持协商时还可更小）。判据是 MMIO 窗口大小。
- 平台 POST 失败时带内无退路（驱动不在、nvflash 不可用），只能 CH341A + SOP8 夹离线刷 SPI。
- `old` 列是 FF 层对该块的回放值：出厂在 FF 链中写了 `0x4184`（`0x20C2<<1`），正常显示 `0x4184 -> 0x416a`；若本次读出的行未覆盖承载 id 的记录，`old` 显示 `0x0000` 且计划额外警告——记录写的是整块新值，不受影响，但必须用 `ffcalc report` 的 `[Fused device id]`（读 `0x8204d8` / `0x82056c`）确认当前身份。
- 媒体引擎位默认就在同一份计划里，于是它与身份位同轮执行，计划按链排序，chain1 的引擎位排在 chain2 的身份位之前，`burntool` 按计划顺序执行，因此中途断链留下的状态是"仍是 CMP 170HX、媒体引擎已放开"，而不是"熔丝已是 A100、ROM 未刷"。身份转换不会释放媒体引擎：`--no-mig --a100` 时那三位仍是出厂关闭，日后要放开就付 §9 说的 3 行那一档。
- **`--a100` 只带身份与能力宣告。** 速率档那两条与 per-GPC RECONFIG 那几条都在默认范围里（§8 末、§14），换不换身份都烧，因此 `--a100` 不重复携带、也不因它们而多花一行。身份与能力宣告本身不碰 `ss_*`，也不碰 chain1 `blk24..28`；它们与那两族的关系只是时序上的：那两族得到的是"没有一次启动依赖主机侧那一步"，而换身份正是让那一步彻底不再发生的事件，所以一份 `--a100` 计划必须与那两族同轮——不是由 `--a100` 负责，而是默认范围本来就带着它们（`--skip rate_select` / `--skip tpc_reconfig` 会撤掉这层保障，见下条）。
- **改身份会连带撤掉主机侧那套易失解锁，刷 vBIOS 不补回来。** 解锁程序的 SEC2 postbl 路径按 `pGpu->idInfo.PCIDeviceID >> 16` 是否为 `0x20C2`/`0x2082` 决定要不要动手，PLM、SS0/SS1、CFG1/LMR、每 GPC 的 `SM_RECONFIG(0x820a40+gpc*4)`、ECC 使能都在这道门槛之后。熔成 `0x20B5` 之后整套不再施加。逐项后果（显存容量不在其内：两张卡实测 81920 MiB 正常，CFG1/LMR 那一步撤掉不影响容量）：
    - 计算块速率：`ss_ffma`/`ss_fmla16`/`ss_fmla32`/`ss_imla0..4` 这八个选择子回到熔丝那一档，即 1/32——除非那两条记录已经烧进去（默认范围就带，§8 末），那种情况下熔丝说的就是满速，这一步撤不撤都一样。**FP64 不含在这八项之内**：它有自己的 `ss_dp`，undo 位在 column fuse（§8 末），默认计划那两条记录管不到。撤掉覆盖之后 FP64 与这八项同时受限，但出路不同：这八项可以烧 FF 永久解决，FP64 只能继续用 `SS1` 的 dp 位。
    - 每 GPC 的 `SM_RECONFIG`：判式是 `STATUS = DISABLE | DEFECTIVE | CTRL_OPT | (RECONFIG & ~RECONFIG_OVR)`，驱动写 `0x820a40+gpc*4 = 0xff` 把最后一项整族抵消掉。2026-12-01 台架只读探针实测这一步生效（八个 GPC 全 `0xff`），所以"撤掉这一步之后最后一项还有没有内容"本仓库测不了——只读过带这一步的卡。2026-12-03 那份外部读数把这一项落地了：那块 die 的 `RECONFIG` 就是 chain1 `blk24..28` 里的每 GPC 一字节，它的 `0x820a40+gpc*4` 读 0 而 `STATUS` 仍禁着两颗 TPC0，位就是这么认出来的（§14）。默认计划因此按卡自己的读数派生这些块的新记录（该 die 为 `0x00000681` + `0x00000701`，118 → 122 SM），不需要 `--a100` 来触发：不带这几条，任何没有那一步的启动都会扣掉四个 SM，而换身份把这件事定在换身份后的第一次冷启动。本仓库那张 die 当时比熔丝允许少的那 8 颗（GPC0/2/6/7 各 bit0）不记在这一步头上，见 §12。
    - DRAM ECC：`ECC_CTRL = 0x41`（master + sideband）由该步写入，`OPT_ECC_EN` 出厂为 0 且该位在硬行里（FF 记录改不到），所以不跑解锁程序就没有 ECC，容量不受影响（侧带 ECC 不占主存）。
  清单里那八个速率选择子与每 GPC 的 RECONFIG 有 FF 入口，而这两项已由默认计划的记录落地（`--skip rate_select` / `--skip tpc_reconfig` 才会把它们退回未烧，那时它们才算在这道门槛的账上）；其余各项都属于"每次启动必须由主机侧做"的一步：要么把解锁程序的 devId 门槛放宽到 `0x20B5`，要么接受一枚 FP64 仍限速、没有 ECC 的 A100。RECONFIG 那一项在没有这一步时到底扣几颗，本仓库没有测过——外部那块 die 的数字是四颗。
- **外部报告还有一条前置条件**：只改 DEVID 不够，A100 VBIOS 在 SS0/SS1 未落地时拒绝跑计算（40GB 那版最严格，操作者报告连 IDA/IDB 互换都起不来）。也就是说"刷完 A100 ROM 身份正常、算力没解锁"是这条路径的预期失败模式，不是烧写事故。
- **`DEVIDB` 写的是真 A100 的 VF id `0x20F5`。** 它是 id 对的第二半、SR-IOV/VF 用的 id：社区 15 卡对照表里每张 GA100 都是 `DEVIDB = DEVIDA + 0x40`（40GB 为 `0x20B1`/`0x20F1`，80GB PCIe 为 `0x20B5`/`0x20F5`），本仓库三块 die 出厂两半同为 `0x20C2`，因为 CMP 把同一个 id 填了两份。外部转换报告只烧 DEVIDA，并把 DEVIDB 列为可选——只在需要 vGPU 时烧、且要在刷完 vBIOS 之后，MIG 不需要它。本仓库默认带上以贴近真卡（同轮、多一条记录），`--skip pcie_devidb` 复现报告的 DEVIDA-only 形态；两张半 id 落在同一个 24 行窗口内，不额外付窗口成本。
- **另有一条不动 FF 池的等价路线（外部单人报告，本仓库未验证）**：在 IFF 窗口里烧 IFF-op 记录（指令行 + 数据行，例如 `SS0 = 0x88888888`、`SS1 = 0x8`），持久但不消耗 FF 行。该路线要求指令行在前、数据行在后，且这类记录会终止 FF 池的继续执行，因此必须是本轮最后烧的记录。`ffcalc` 目前只生成 FF 记录，不生成 IFF-op 记录。

## 11. 采集探针的操作规则

`scripts/ffscan.sh` 从 `ffcalc/data/ga100-fuses.json` 生成 `ffprobe.ko`：`ioremap(bar0, PROBE_MAPLEN)` → `readl` 全表（130 词，不含 RIR 宏：切读 RIR 要写 `FUSEDEBUG` bit1，words 通道就不再是零写入）→ 可选 `CMD_READ` 512 行 → `pr_info` → 自卸载（`return -EAGAIN`）。规则：

- **只在卡空闲时加载。** `ffscan.sh` 检测到计算进程时拒绝 `insmod`（rc=3）；`FFROWS=1` 时主机侧解锁程序的 keeper 进程也视为占用。`FORCE=1` 是显式承担后果的覆盖开关，不是常规参数。
- **映射长度由寄存器表自动推导**（当前 `0x9a5000`，覆盖到 `0x9a3c7c` 的 FB/HBM 侧寄存器）。表项超出 `ioremap` 范围时 `readl` 不产生干净错误：本仓库在该状态下遇到过 `insmod` 被内核终止、整机需要重启。两层防护：生成器在表项超出 BAR0 时拒绝生成；模块内做运行时边界检查，越界表项打印 `SKIPPED` 而不读取。
- words 通道对设备零写入；`capture.py` 默认以 `O_RDONLY` + `ACCESS_READ` 映射 BAR0，只有 `--read-ff-rows`（CMD_READ）与 `burntool burn`/`swiff` 请求可写映射。
- **目标内核可能既不让映射 sysfs 的 `resource0`，也不让用 `/dev/mem`。** 实测一台驱动在场、`CONFIG_IO_STRICT_DEVMEM=y`、`lockdown=[none]` 的机器：`resource0` 的 mmap 一律 `EINVAL`（连 `O_RDONLY` + `ACCESS_READ` 也一样，与是否可写无关），`/dev/mem` 在 BAR0 物理区间上 `EPERM`，而 BAR1 那类 aperture 区间反而映射得动。此时 userspace 路线整体不可用，唯一读法是本节这份探针模块（`ioremap` 不受这两条限制），规则照旧：卡空闲才加载，keeper 在跑就不做 `CMD_READ`（停 `cmp-hbm-lease.service` 是安全方向——没有 lease 时所有卡停在忙时钟上，代价是瓦特不是卡）。
- SW-IFF 预演（`burntool swiff`）会把 `EN_SW_OVERRIDE(0x820040)` 写成 1 **并保持到冷启动**（代码只还原 `FUSEADDR`）。这不是无害的：`report` 那句 `floorsweep override (CTRL_OPT_*): INERT` 会变成"这条路活着"，`CTRL_OPT_*` 影子寄存器当轮开始影响读数，而 `ss_*` 那批影子寄存器本来就有残值（未加覆盖的卡读 `0x73045046`/`0x00000007`，见 §8）。想清干净就冷启动，别拿预演后的影子读数当基线。做计划不必等那次启动：这种状态下采的快照照样出 RECONFIG 记录，逐 GPC 定级且已把覆盖路计入（§14）。
- 免驱态刚烧完不要依赖 `CMD_SENSE` 刷新 FF 层：或冷启动，或 `revert` 后 `echo bus > .../reset_method; echo 1 > reset` 触发 bus reset 并重新映射 BAR0，再读新行。读回 `0x00000000` 不等于烧坏。

## 12. 已确认基线（本仓库三张卡）

- 一次完整烧写闭环：17 条记录，行 304–320，`fbp 0x852→0x840`、`fbpa/fbio/rop_l2 0xc0330c→0xc03000`、`gpc→0x20`、`tpc4→0x40`、`tpc7→0x20`、`pes→0x38000`、`nvlink/sys_pipe→0`、Gen4 位清零（block39 的两个 `DISABLE_GEN3_SPEED` 位 + `MAGIC_BITS_D` bit25）。冷启动后 `PMC_BOOT_0 = 0x170000a1`、`CRC_STATUS = 0x55`、FF 区除新 17 行外零改动、defective 全部不变。
- 两张 80 GiB 潜力卡当前状态：512 行快照齐全，`plans/*.burn.json` 为 0 记录（潜力已全部落地）；`GPU-38bbb4b3…` 124 SM / `fc497d01b8255867`，`GPU-85b20be7…` 108 SM / `3ab5093e8f9f78b5`（该卡 `gpc_disable = gpc_defective = 0x20`，即一个 GPC 由硅片缺陷限制）。
- 每 GPC 的 TPC 状态有两个寄存器，含义不同，不要当成同一个字：map 里的 `fused` 是 `OPT_TPC_GPCi_DISABLE(0x820760+gpc*4)`，对应外部那条等式右边的 `DISABLE`；map 里的 `status` 是 `0x820c38+gpc*4`，对应那条等式的**左边**——外部写作 `STATUS = DISABLE | DEFECTIVE | CTRL_OPT | (RECONFIG & ~RECONFIG_OVR)`。所以 `status` 与 `fused` 不相等不是"熔丝层自相矛盾"，而是有一个运行时项在给该 GPC 增加 disable；往 `DISABLE` 补烧记录改不动它。（`0x820760` 这个地址与本仓库 map 逐字相同，这一条两边对得上。）
- SM 一侧的结论（潜力表 + 上面两个寄存器 + `defective` 段，四份快照）：FF 记录能影响的只有 `DISABLE & ~DEFECTIVE`；三块 die 上这个集合现在都是 0，也就是熔丝允许的 SM 上限已经被现有记录全部放开——`GPU-38bbb4b3…` 上限 124、实际 124（少的两块 TPC 由 `*_DEFECTIVE` 限制，位置见 `defmap`）、`GPU-85b20be7…` 上限 108、实际 108（GPC5 由 `gpc_defective` 标记）、`GPU-b6b9f653…` 上限 124、实际 116（那 8 颗见下面两条，与熔丝无关）。**在保持 CMP 身份的前提下（解锁程序每启动把 `0x820a40+gpc*4` 写成 `0xff`），这三块 die 的 SM 侧没有可改的熔丝位**；没有那一步的那次启动上这句话要重说一遍（换身份只是让它必然发生的一种方式）。chain1 `blk26..28` 那三条 `0x0001`/`0x0100`（行 287/288、294/295、291/292）现在有名字了：它们就是那条等式里的 `RECONFIG`，位段、宽度、极性与 GPC 映射见 §14。本仓库这三份快照是那族寄存器进读表之前采的，缺 `0x820788+gpc*4` 的读数，所以 `report`/`gen` 对它们一律报"未读"而不出行——重采之后才知道这几条该不该烧。至于"清 `blk26` 不会有任何效果"，那句当时写在这里的话只对了一半：在解锁程序把整族 `OVR` 写成 `0xff` 的这次启动里确实测不到效果（`RECONFIG & ~OVR = 0`），但那些位不是死位——没有那一步的启动里，`STATUS` 里多出来的 disable 就是它，这正是这几条记录进默认范围的理由（§14）。外部那次 104 -> 108 仍是他家 die 的状态，本仓库没在自己的卡上测过兑现。
- 熔丝之外还有一处差异，但它不属于烧写范围：`GPU-b6b9f653…` 2026-12-01 实际可用 116 SM，比它自己的熔丝上限（124）少 8 颗；这 8 颗的位置就是 `STATUS & ~(DISABLE | DEFECTIVE)` = GPC0/GPC2/GPC6/GPC7 各 bit0。台架那次纯只读探针（两个寄存器窗口，各一次 insmod，零写入）把外部等式的四项逐个排除：`RECONFIG_OVR(0x820a40+gpc*4)` 八个 GPC 全 `0xff`（驱动那步生效，RECONFIG 已抵消）、`EN_SW_OVERRIDE(0x820040)=0`（`CTRL_OPT` 未武装）、`IFF_RECORD(0x820050)=0x01fb01e8` 且 `IFF_SW_FUSING(0x820088)=0`（无活着的 IFF 记录）、`DISABLE` 与 `DEFECTIVE` 都读 0。剩下唯一的来源是 **`0x820838+gpc*4` 这一族**，读值 `[1,0,1,0,0,0,1,1]`，与那 8 个位逐位相同，八个 GPC 全都满足 `STATUS = DISABLE | DEFECTIVE | 这一族`；另两块 die 这一族全 0、`STATUS` 与 `DISABLE | DEFECTIVE` 逐位相等，所以它不是硅片本身的限制。同次读数：`FUSEDEBUG=0`、`CRC_STATUS=0x55`、`DSOV=1`、`PRIV_MASK=0xffffffff`。
- 这 8 个位的位置怎么算出来的（只用两份快照：`tpc_gpcN_disable` 就是 `STATUS`，`tpc_gpcN_disable__fused` 就是 `DISABLE`，后者只在两者不等时才存在于快照里）：`STATUS & ~DISABLE` 即这些位，每个 GPC 最多 1 位，位置固定在 bit0。烧前那份快照是 GPC3、GPC5（这两块 GPC 的 `DISABLE` 出厂就是 0，`STATUS` 各多 1 位）；烧后那份是 GPC0/2/6/7（这四个 GPC 的 `DISABLE` bit0 正是本轮记录清零的），GPC3/GPC5 这次两个寄存器都读 0。两次位置集合不同 ⇒ 这些位不来自熔丝；而且它们总出现在刚被清零的那颗 TPC0 上，说明是在熔丝放开之后由运行时补上的 disable。同一块 die 的另一次佐证：`0x820838+gpc*4` 每个 GPC 只读 0 或 1，与这些位逐位相同，实现位置紧邻 OVR 阵列（同次读数里 `0x820a00..0x820a3c` 全是 `0xbadf5040`）。
- **关于 `0x820838` 这一族，到此为止，不再做实验。** 可能的解释保留、不作结论：本轮启动里的旧锁存（GSP-RM 那份熔丝缓存是候选），或者 RIR 替换读落在这一项（这块 die 的 RIR 出厂已写满，15 槽读 `0xffff`，enable 位为 1）。要区分二者，要么整机断电（台架另有两张卡在跑任务），要么写一个含义未确认的寄存器。而结论不依赖这个区分：`0x820838` 是运行时寄存器，FF 记录无法改变它，**所以这 8 颗 SM 不能靠烧熔丝取回**；要取回它，只能在主机侧每次启动做一步（与 ECC、FP64 速率同一类），属于解锁驱动的范围。将来要写进驱动补丁时，再用因果实验（给它写 0，看 `STATUS` 是否跟着清零）确认含义。
- 烧写在 SM 一侧的实际效果，本仓库有烧前/烧后两份快照可查：同一块 `GPU-b6b9f653…`，熔丝允许的 SM 上限从 74 变为 **124**，实际可用从 70 变为 **116**。依据是两份快照的 option word 差异：`gpc_disable 0x13 → 0x0`（GPC0/1/4 整块放开）、per-GPC fused TPC disable 由 `ff ff 01 00 ff 00 01 01` 变为 `00 80 00 00 08 00 00 00`（剩下的 GPC1 bit7、GPC4 bit3 都由 `*_DEFECTIVE` 限制，位置见 `defmap`）、`nvlink_disable 0x7 → 0`、`pes_disable 0x703f → 0`、`sys_pipe_disable 0xfe → 0`；存储堆四个词烧前烧后逐字相同（§13 那 5 条记录加 5 条回退，最终回到原值）。两份快照的差异行只有 301–334。
- 快照时效（避免下次对不上）：`cards/b6b9f653-….json` 是烧前那份（`bdf` 记 `0000:06:00.0`，行 301–334 全 0），`GPU-38bbb4b3…`、`GPU-85b20be7…` 两份是当前态。烧后重采（同 uuid、同 fingerprint `98fa952a1b14bc89`、`bdf` 已是 `0000:09:00.0`、行 301–334 是那 34 条记录）留在仓库外的采集文件里，本节"上限 124 / 实际 116"两个数出自它。要么按 `capture` 重采覆盖，要么在文件名上标出烧前/烧后，不要当成同一时刻的读数使用。
- 同次读数的其他信息（以避免重复探测）：`0x820a00..0x820a3c`、`0x8208b8..0x820964`、`0x820cb8..0x820d34` 那几段读 `0xbadf5040`＝寄存器不存在，`0x820a40..0x820a5c` 是 OVR 那一带唯一实现的阵列，外部表说的"per-GPC RECONFIG_OVR 位置"由这次读数确认；`STATUS` 族在 `0x820c58..0x820cb4` 之间全 0，per-GPC 那份没有第二个副本。
- 硬行侧基线（三张卡）：`*_DEFECTIVE` 的位置用 `defmap` 从快照重算，`fbp_defective` = 行26 bit16..27 唯一解，`pes_defective` = 行34 bit20..行36 bit11 唯一解；三块 die 的"两份不等值"行号完全相同（21 行：18、48–80 偶数、84、86、94），`CRC_STATUS` 同时仍为 `0x55`。`fbpa`/`fbio`/`rop_l2_defective` 是每个 FBP 两位的编码，折算后与 `fbp_defective` 逐位一致（三张卡都是），所以四寄存器一份判断可当快照自检用。
- 显存容量的两条实测边界：`GPU-b6b9f653…`（8 GB SKU，`fbp_defective = 0x2d`）64 GiB 是硅片限制，FF 记录无从改动；把该行 disable 位清掉后 `STATUS_OPT_FBP` 跟着目标变成 0x1f，但 `PTOP_GFW_BOOT` 读 `0x1`、`gsp_riscv_status` 为 0（GSP-RM 停在 booter 取指），冷启动仍是 64 GiB。**影子读数通过不是容量类计划的成功判据。** 该位段一次完整往返（含宏停在半完成状态与回退）见 §13。
- 同卡 RIR 由外部工具读出为 rows 0–6 全 `0xffffffff`、row7 `0xffff0923`：16 个槽位全部耗尽，`0x0923` 解出行18 bit8 强制 1，与该卡 row18/row19 仅差 bit8 互为印证。一个硬行位需一条记录 ⇒ 该卡的天花板在本卡上没有可写入口。本仓库不读也不写该宏（切换读多路器要写 `FUSEDEBUG` bit1）。这份证据只覆盖那一块 die，本仓库没有在任何一块 die 上重读过 RIR。
- `OPT_ECC_EN`（行 6/7 bit28）与 FP64 的 undo 位同处硬行，所以"把 ECC 熔成永久"的入口与 §8 末那条完全相同，也全部堵着。现状已够用：`ECC_CTRL = 0x41`（master + sideband），`nvidia-smi -q -d ECC` 报 Enabled，容量仍是 81920 MiB（侧带 ECC 不占主存），烧熔丝唯一多拿到的是"不依赖主机侧那一步"，代价是一次不能回退的写入。判据也缺：手上没有任何一张熔丝 ECC 开着的卡可对照位序与极性。
- 硬行这条路唯一真正缺的是**一份新的 RIR 自由槽读数**，而它本可以做成纯只读实验：`FUSEDEBUG(0x820060)` bit1 是切换读多路器的写操作，置 1 → 读 8 行 → 清 0 → 读回确认宏仍指向主阵列。没做的原因是副作用不是读：bit1 即外部文献的 `RWL`，为 1 时 `FUSEWDATA` 的含义从 FF 记录变成 RIR 记录（§4 判据要求整字为 0 就是这个理由），而 DSOV 的影子名正是 `FUSE_DIS_SW_OVR`——万一这一位连带把 DSOV 推成 1，主机侧整套覆盖当场失效（§10）。冷启动恢复默认，退路是明确的。在此之前 `rir.py` 只做解码。
- 复核（卡上有负载时）：`FORCE=1 FFROWS=0` 在负载卡上能拿到新的寄存器读数（探针打印完读数后以 `-EAGAIN` 退出、不常驻），但拿不到行读数——快照里的 512 行因此是上次采集的。两卡的 option word 与上次逐字相同（熔丝读数幂等再确认）。`FUSE_DEBUGCTRL` 读 `0x0`：读多路器指向主阵列，快照里的行就是主阵列的行。`FUSE_DEBUGCTRL_PLM` 两块 die 都读 `0x33`（外部 dump 记 `0xff`）：它是写权限侧的影子，不参与任何判据。

## 13. 存储堆严格遵守屏蔽值（`GPU-b6b9f653…` 往返实录）

**规则：计算核心与存储堆，不要开出厂标为坏的模块。** `*_disable` 只能是 `*_defective` 的超集，方向唯一——FF 记录能往活模块上再加 disable，不能把 `*_defective` 标记的模块读成活的。少烧一行只是少拿容量，多清一位可能让卡起不来。下面是清掉这些 disable 位的一次完整往返。

**入场**（8 GB SKU，槽位 `0000:06:00.0`）：`fbp_defective = 0x2d`，`fbpa = fbio = rop_l2_defective = 0xcf3`，四个 disable 词逐位等于 defective。FF 池里已无"仅为 SKU 而关"的分区，想换容量只剩清掉 defective 位对应的那些 disable 位这一条路。

**烧写**：5 条记录，行 325–329（chain1 blk5/6/7/19/20，即四个 disable 词承载的全部块），`fbp_disable 0x2d→0x21`、`fbio`/`fbpa`/`rop_l2_disable 0xcf3→0xf0`。

**记录层全部合格**：逐行回读等于记录；出厂行 0–221 零改动；`CRC_STATUS = 0x55`；`OPT_FBP_DISABLE = 0x21`、`STATUS_OPT_FBP = 0x21`——影子宣告 10 个分区。

**后果一：GSP 起不来。** 冷启动报 `gpuWaitForGfwBootComplete_TU102: failed to wait for GFW_BOOT`：`PTOP_GFW_BOOT = 0x1`、`gsp_riscv_status = 0`，停在 booter 取指。原因就在几何上——影子宣告 10 分区，硅片只有 8 分区。显存仍是 64 GiB。

**后果二：熔丝宏停在半完成状态。** 传导链四步：

1. defective 块的 disable 位被清，重载后的几何第一次把那几个堆当作存在——这是根因，问题在 FF 内容，不在时序；
2. 每次上电必发的 `CMD_SENSE` 重新锁存整条 sense/latch（含 floorsweep），控制器便按这份 10 分区几何初始化存储堆；
3. 该步不返回，宏停在半完成：控制字已更新（`EFP_STATUS` 0→1），状态字不再更新（`FUSECTRL` 由 `0xE0040000` 变 `0`，另一次直接是 `0xBADF510E`）；
4. 只能彻底断电消除，而问题出在 `CMD_SENSE` 上 ⇒ 每次上电都停在同一条命令，窗口再也用不上。等待上限由 2 s 提到 20 s 无区别，不是超时太紧。

**判据侧事实**：那几次上电的入口读数全是 `DSOV=0`、`SBFE=0`、`FUSEDEBUG=0`、`CRC=0x55`、`FUSECTRL=IDLE`，§4 判据 OPEN；烧写前对 5 行重发 `CMD_READ` 也全部正常。`CMD_READ` 不触发 sense/latch，"能读"与宏健康无关。宏是否走得完，只有 SENSE 之后读一次 `FUSECTRL` 才能判定。

**天花板（动手前即可判定）**：`fbp_defective` 住在 row26 bit16..27，FF 记录编码 `(chain, block)`，任何 `(chain, block)` 都落不到硬行；唯一能改硬行读数的 RIR 在该 SKU 上 16 槽全满（§12）。所以这次改动不会增加显存，代价是 5 行熔丝、若干次上电，外加把卡置于"起不来也烧不动"的状态。

**该出口只适用于本卡，不构成修复方法。** 换上一份显存低一档（1400 MHz 档）的 vBIOS 后，同一 FF 内容的同一条 `CMD_SENSE` 走完了（宏回 IDLE，§4/§5 断言全部成立），窗口重新可用；随后烧 5 条回退记录（行 330–334：`0x679f0141`、`0x98000181`、`0x006701c1`、`0x816804c1`、`0x06790501`），四个 disable 词重新等于 `*_DEFECTIVE`，回到 8 分区 64 GiB。

这里没有"降到某档就必然过"的规律：vBIOS 档位只决定该步恰好能不能过，根因始终是几何过宣告。本卡恰好存在低一档的 vBIOS、且恰好那一档能通过，两个恰好缺一不可。换一块 die 或换一组屏蔽组合，可能连低一档也过不去——那时宏每上电都停在半完成，带内既起不来也烧不动，退路只剩离线刷 SPI，而该卡 RIR 无空槽，连"用 RIR 把硬行读数盖回去"都没有入口。**这类没有带内退路的操作，动手前要先确认自己有没有第二条 vBIOS。**

**两点操作规则**：

- 存储堆四个 disable 词必须同轮改同一组位。该轮按仓库的每 FBP 两位折算，`0x2d→0x21` 放出的是 FBP2/3，`0xcf3→0xf0` 放出的是 FBP0/5：四个字各自宣告 10 分区、并集 12 分区。这四个词是同一个判断的两种写法（`fbp_disable` 每 FBP 一位，另三个每 FBP 两位），三块 die 出厂与烧写后都一致，所以不一致就是计划或快照有问题：`report` 自检并打印（四个词没读全时打印未读哪几个并注明未自检，未自检不等于通过），`gen` 拒绝由本轮烧写造成的不一致（消息给出四个词各自折算后的集合与应写的值），`sim` 在写卡前拦同一件事。只改一个词的后果就是上面那条：分区宣告存在、它的 FB fabric 仍关着。
- `gen` 默认 `REFUSED` 这类目标值（`--allow-hard-floor` 才放行）。RIR 没有空槽时不要为显存去清 defective 位对应的 disable 位：收益恒为 0，风险是卡永久停在起不来的状态。

**定位结论**：问题位置已经清楚——`CMD_SENSE` 重锁后的几何，即按 `disable | defective` 折算的可用集合大于硅片集合。它可以预判，因而不是可修复：判据在烧前就能算出来，所以规则是别开，不是开了再想办法。

## 14. 计划包含 per-GPC 的 fused RECONFIG（默认在内，`--skip tpc_reconfig` 退出）

外部那条等式的第四项现在有位段。硬件算每个 GPC 的 TPC 状态用的是

```
STATUS_OPT_TPC_GPCn = DISABLE | DEFECTIVE | CTRL_OPT | (RECONFIG & ~RECONFIG_OVR)
```

| 那一项 | 在哪读 | 快照里的键 | FF 入口 |
|---|---|---|---|
| `DISABLE` | `0x820760+gpc*4` | `tpc_gpcN_disable`（与 `STATUS` 不等时另存 `...__fused`） | 有，默认计划已清 |
| `DEFECTIVE` | `..._DEFECTIVE` | `tpc_gpcN_defective` | 无（硬行） |
| `CTRL_OPT` | `0x8208xx`，只在 `EN_SW_OVERRIDE=1` 时活着 | 不读 | 无 |
| `RECONFIG` | `0x820788+gpc*4`（GPC0..5）；GPC6/GPC7 用镜像地址 `0x820b94`/`0x820b90`，与 `defective` 族在 `0x820b80`/`0x820b84` 的实测翻转同构，地址本身出自同一份社区表，本仓库未独立验证） | `tpc_reconfig_gpcN` | **有，就是本节** |
| `RECONFIG_OVR` | `0x820a40+gpc*4` | `tpc_reconfig_ovr_gpcN` | 无（每启动由主机侧写） |
| 未命名的运行时项 | `0x820838+gpc*4` | `tpc_latch_gpcN` | 无，见 §12 |

`RECONFIG` 的熔丝位置是 chain1 每 GPC 一字节，起点 chain1 bit `392 + 8*gpc`：`blk24` 高半字 = GPC0、`blk25` 低 = GPC1、`blk25` 高 = GPC2、`blk26` 低 = GPC3、`blk26` 高 = GPC4、`blk27` 低 = GPC5、`blk27` 高 = GPC6、`blk28` 低 = GPC7。`blk24` 低半字与 `blk28` 高半字不属于任何 GPC：读到非 0 时 `report` 点名警告，记录只清已归因的位，残字节原样写回。位为 1 即禁用该 GPC 那一颗 TPC，清一位拿回 2 颗 SM。

- **证据按 GPC 分级**，`report` 每行末尾的 `evidence:` 就是级别名。GPC3/GPC4/GPC7 出自 2026-12-03 那份外部读数里的两份独立卡（`blk26=0x0001`+`blk28=0x0001` 与 `blk26=0x0101`，两次都由该卡自己的四项读数闭环）；GPC5 另有一条本仓库线索（`GPU-b6b9f653…` 烧前快照的 `STATUS-(DISABLE|DEFECTIVE)` 恰在 GPC3 与 GPC5 各多一位，而那份快照的 `blk26` 低半字与 `blk27` 低半字正是 `0x01`）；GPC0/GPC1/GPC2/GPC6 是同一 stride 的外推，没有读数支持。外推的位置若错，该位就不在该卡 `STATUS` 里，判为 `contradicted`，连一行都不出；若两项 fused 读数一致而 GPC 名字错了，记录清的仍是本卡真正生效的那一字节，错的只是报告里的 GPC 标号。两种情形都不会连带改到该块的其它内容。
- **记录值是算出来的，不是抄来的**：新值 = 现值 & ~本卡可归因的位。外部那块 `blk26=0x0101` 的 die 上这等价于整块清零（`0x00000681`），只因那块 die 的 `blk26` 除 GPC3/GPC4 两位之外没有内容；换成一块 `blk26=0x0103` 的卡，答案就是 `0x00020681`（残字节 bit1 留在块里）。抄来的记录在 `sim` 里 FAIL：它清的位落在本卡归因之外，等于花掉一行却说不出理由。
- **哪些位出行、哪些只记账**（`reconfig.py` 分类，逐 GPC 打印）：`confirmed`（该卡 `STATUS` 认这一位）出行并计入 SM 收益；`masked`（本启动 `OVR` 读 `0xff`，主机侧正在抵消它）出行，不计入本次启动的收益，写明得到的是"没有那一步的那次启动"那一份（换身份时那次就是下一次冷启动）；`off_gpc`（该 GPC 被 `gpc_disable` 关着，`STATUS` 对整块 GPC 全是 1，无从判别）同 `masked`；`fused_window`（覆盖路已武装且该 GPC 的状态字不闭合，见下两条）同 `masked` 出行，单列为 `tpcs_fused_window`/`sm_fused_window`；`contradicted`（`STATUS` 不认）、`not_pool`（`0x820788` 有而 chain1 没有——那份 RECONFIG 不来自 FF 池，烧块改不动它）、`dead_tpc`（`gpc_defective` 标着的 GPC 在硬行上，没有 FF 记录能开一个死 GPC）都不出行；归 `0x820838` 那一族的位（`latch_bits`，§12）等式照样闭合，只是那几颗 SM 没有 FF 入口，报告点名说明。
- **拒绝是整族一起的**：`0x820788` 族没读（本节之前采的快照）或读到 `0xBADFxxxx`（BAR0 未实现处的读数，不是值）→ 一族一句警告、不出行；八个 GPC 状态字缺任何一个 → 同样无法归因；`EN_SW_OVERRIDE` 本身没读 → 无法判断易失那一项是否活着，什么都不能归因。这种快照仍然生成计划时，计划文件带 `incomplete` 标记（§5 第 1 步）：这个族本应产出的行，`sim` 与 `verify` 都看不见。
- **`EN_SW_OVERRIDE=1` 逐 GPC 定级，不再整族拒绝**——这是窗口内的状态，也是 `burntool swiff` 之后到下一次冷启动之前的状态（§11）。旧规则在此把整族拒绝，理由是 `CTRL_OPT` 活着、内容读不到，所以 `STATUS` 不能作为证据；这个理由当时没有实测过，在本台架上也不成立：同一颗 die 在窗口内外各采一次（2026-12-03，`fp-58bf9ac855da7053` 与 `fp-fc497d01b8255867`），两份读数只差 `en_sw_override`（`0x1`/`0x0`）与 `dsov_status`（`0x0`/`0x1`）两个位，八个 `tpc_reconfig_gpcN`、`tpc_reconfig_ovr_gpcN`、`tpc_latch_gpcN`、`tpc_gpcN_disable`（含 `__fused`）与 `tpc_gpcN_defective`、`gpc_disable`/`gpc_defective`、重放出的 chain1 `blk24..28` 以及 `feat_ovr_*`/`ss_*` 那一岛全部逐位相同。开窗要一次物理断电才出得去、再进得来（§2、§10），在此拒绝等于用一次窗口换一个读数本来就支持的归因。覆盖路真正改变的是状态字能证明多少，而这件事逐 GPC 可判：三个可读项已把该 GPC 的状态字解释完整（`unknown_bits == 0`）时，这个字不需要易失项出任何力，其位保留 `status` 证据；仍留有未解释位的字，在覆盖路武装时说不出是哪些项扣掉了那几颗 TPC，其位转为 `fused_window`——仍由本卡自身的两个融合源（chain1 字节 + `0x820788`）推出，仍出行，单列为保险级，且 `closes=False` 使 SM 数字标明为不完整。一个 GPC 的未解释位不影响其余七个；旧规则是一次就把整族作废。
- **行代价按 die 的字节位置**：同一块里的两个位共用一条记录，落在两块就是两条。外部那块 `blk26=0x0101` 的 die 是一条记录 1 行；那对 GPC3+GPC7 的卡是两条 2 行（`0x00000681` + `0x00000701`）。`blk24..28` 里没有别的已映射字段，所以别的烧写带不走这几位、行数不会被摊薄——只有字节本来就是 0 的 GPC 不出行。`gen` 按本卡本轮实际带的记录打印这个数字，不做"外部说 1 行就 1 行"的记账，也不会在 `--only`/`--skip` 只带家族一部分时引用一条本计划里根本没有的记录。
- **为什么在默认范围里**：主机侧那步 `OVR=0xff` 每启动都带一个前提——PCI device id 读到 `0x20C2`/`0x2082`（§10）。带着 CMP 身份的卡今天被它抵消着，所以 `STATUS` 里看不出这一项；可任何没有那一步的启动（没跑解锁程序，或 devId 不在门槛内）都会让第四项从"被抵消"变成"生效"，由它关闭的 SM 只能靠熔丝取回。这与那两条速率记录进来的理由完全相同，也与是否换身份无关；换身份只是让这个后果更早发生。`--skip tpc_reconfig` 是在已知后果下的显式退出选项，计划会就此警告一句。同一份计划里有身份记录时，chain1 的这几条排在它们之前：断链留下的状态是"仍是 CMP 170HX、TPC0 已放开"，而不是"自称 A100、主机侧已不再抵消 RECONFIG"，后者少几颗 SM 却说不清是哪几条没落地。
- **校验**：`report` 的 `[RECONFIG]` 段打等式、逐 GPC 的四项读数、派生记录、该卡 SM 现状与去掉这一项之后的数；`sim` 重放之后按本卡读数重算每条 `blk24..28` 记录，两种情况 FAIL——清了未归因的位（抄来的记录），或记录改完之后什么也没有得到（行耗在零值上）。烧后冷启动应看到 `tpc_reconfig_gpcN` 读 0；`STATUS` 里那一位在不在取决于本启动的 `OVR`，SM 数的兑现要等不再有 `OVR=0xff` 的那次启动——没跑解锁程序的那次，或解锁程序的门槛按新 devId 不再命中的那次。本台架三块卡都还带着解锁程序，所以这一项的兑现本仓库从未测过。

## 15. 速查

| 症状 | 原因 | 处置 |
|---|---|---|
| 写了记录但行仍为 0 | 写进了只读口 `FUSEDATA` | 写 `FUSEWDATA (0x82000c)` |
| `PLM_FUSE` 写不进 | 由 `WDATA_WR_SECURE` 门控 | 写 `WDATA_WR_SECURE=0`，PLM 自动放开 |
| 冷启动后 `SBFE_SHADOW` 仍为 1 | 冷启动恢复默认值 | `DSOV=0` 时写 0 即授权，属正常 |
| `DSOV=0` 但写入不生效 | `PRIV_MASK` / `PLM_FUSE_WDATA` 未放开（近失状态） | 不是可用窗口，重新冷启动 |
| `FUSECTRL` 读 `0xBADFxxxx` | 命令失败，控制器锁死 | 停止读 → 断电冷启动 → `CMD_SENSE` 评估（§7） |
| `FUSEDEBUG` 非 0 | 外部报告称 bit1（RWL）选择 RIR 宏，读到的是 RIR 的 8 行而非主阵列（该后果未复现） | §4 判据要求 `FUSEDEBUG=0`，不满足即不得烧写 |
| 影子读数与计划一致，但显存没变、GSP-RM 起不来（`PTOP_GFW_BOOT=0x1`、`gsp_riscv_status=0`） | 目标值清掉了 `*_DEFECTIVE` 置位的块：`STATUS_OPT_*` 跟的是 `OPT_DISABLE`，硬行位 FF 记录够不到 | 不是烧写失败也不是可救状态：`defmap` / `report` 的 `[Hard rows]` 段核对天花板；`gen` 默认拒绝该目标（`--allow-hard-floor` 才放行）。实测发生在 8 GB SKU 卡（`fbp_disable == fbp_defective == 0x2d`），完整往返见 §13 |
| `CMD_SENSE` 不返回 IDLE：`FUSECTRL` 由 IDLE 变 `0`，或 `0xBADF510E`，同时 `EFP_STATUS` 由 0 变 1 | FF 内容宣告的几何包含 defective 堆，宏的 sense/latch 在该步走不完；vBIOS 档位只决定这一次恰好能不能过（§13） | 彻底断电；带内没有稳定退路——本卡靠恰好可用的低一档 vBIOS 才恢复窗口，没有可通过的档位时只剩离线刷 SPI。该状态下不得重试 `CMD_PROGRAM`，也不要把纯读判据 OPEN 当成窗口可用 |
| `report` 报 `CROSS-CHECK FAILS` | 快照的四个 `*_defective` 折算后互不相等，或四个 `*_disable` 折算后互不相等（三块实测 die 两组都等值，且都是每个 FBP 两位的编码；`samples/blog_card_example.json` 的 `rop_l2` 带半对，就是不等的例子）；四个 disable 词没读全时改为打印"未自检"，未自检不等于通过 | 容量按 `fbp_defective` 读；disable 组不等说明这张卡正处在实验中途或快照混了两张卡的读数，此时 `gen` 只拒绝由本轮烧写新造成的不一致 |
| 默认计划里没有 NVJPG/OFA 位 | 快照缺 `OPT_*`/`STATUS_OPT_*` 对，或给了 `--no-mig` | 用当前采集表重跑 `ffscan.sh`；`--set` 不能绕过缺字，`--mig` 只解决 `--no-mig` |
| 计划说 RECONFIG 那一族"未读"（`tpc_reconfig_gpc0..7` never read） | 快照早于这一族进读表（2026-12-03 之前采的），或该次读取落到 BAR0 未实现处（`0xBADFxxxx`） | 重跑 `scripts/ffscan.sh` 再出计划；确定这一轮不烧这几行就 `--skip tpc_reconfig`，见 §14 |
| 烧完 RECONFIG 记录、冷启动后 `nvidia-smi` 的 SM 数没变 | 本启动的 `OVR` 又被解锁程序写成 `0xff`，这一项整个被抵消（§14） | 是预期而非烧写失败：按计划的 `[RECONFIG]` 段那对 SM 现状/after 核对，兑现要等没有那一步的启动；`FF` 层回读 `tpc_reconfig_gpcN` 读 0 即为已落地 |
| 换完身份 SM 比熔丝上限少几颗，`report` 的 `[RECONFIG]` 段点名一位 `STATUS` 里的 disable 没有归属 | chain1 `blk24..28` 的 fused RECONFIG 位不再被 `SM_RECONFIG_OVR` 抵消（§14），或那几位属于 `0x820838` 那一族（§12，无 FF 入口） | `report` 读派生记录与 SM 现状/after 两个数，`gen` 默认就按卡带上这几条 |
| 烧完某个 `STATUS_OPT_*` 仍非 0 | 该单元物理缺陷 | 非烧写失败，不得补烧 |
| 开/关 MIG 后显存显示 8192 MiB、slice 缩成 `1g.1gb` | 驱动内 FLR 恢复出厂几何 | 重启，让解锁程序先恢复几何 |
| 烧完 devid 后卡不 POST | 熔丝为 A100、SPI 内为 CMP ROM | 刷 A100 80GB PCIe vBIOS；已挂死则 CH341A 离线刷 SPI |
| 刷了 A100 ROM 仍卡 VGA | 平台未给出 128G prefetchable BAR1 | `Above 4G` / `CSM=off` / `Re-Size BAR` / `MMIO High Size ≥ 128G` |
| 计划行号与上一轮不同 | 每轮的可用空白行位置随已烧行前移 | 每轮烧完重新 `scan`，以新计划为准 |
| `insmod` 长时间无输出后被终止 | 控制器忙或映射越界 | 检查卡是否空闲；确认 `ffprobe.c` 由当前表重新生成（`PROBE_MAPLEN` 覆盖全表） |

# 社区赛计分语言的代数约束与可更正榜单

`examples/source.txt` 是场地方提交的演练源码，`examples/scenario.json` 保存合成场景、
设备回执及交接记录，`examples/manifest.json` 保存两个输入文件的字节指纹。
引用均指本地虚构地点和对象。

本仓库在交接读取器 `bundle.py` 之外，实现了一套**适于分段执行的计分语言**
（包 `scorelang/`，仅依赖 Python 标准库，Python 3.11+），覆盖：

1. 有类型记录、可合并汇总、仅同分使用的比较链、场次不足的未定名次；
2. 编译产物的分段适用性分析（哪些局部汇总任意分组后同结果，哪些依赖全局
   顺序或对手汇总）；
3. 代数声明（`associative` / `commutative`）的反例核验：给出原语与具体
   合法记录组合反例；
4. 事件溯源回放：重送幂等、判罚取消与原始扣分事实核对、比分更正、
   pending/final 完赛登记、事件到达顺序收敛；
5. 已发 rev=1 榜单按原裁决复查、更正榜按“哪一场 / 哪个决胜项”归因、
   最终可宣布名次与缺组待定部分的区分；
6. 基于已领取回执的纪念品台账：旧领取不随更正转移，独立名次继续兑现；
7. 多种分段策略下编译结果一致性校验，并实际跑通发布、领取与更正。

## 资料约定（沿用交接说明）

比赛行是 `[比赛号, 主队, 客队, 主得分, 客得分]`。`partitions` 仅是现场分批
到达的次序，不改变比赛身份。事件可重复提交，取消判罚的记录要和原始扣分
事实核对。对手积分指规则要求范围内对手当前有效总积分，仍待完成的比赛
保留未定范围。

## 检查交接

根目录执行 `python3 -m unittest -v` 运行全部测试（含 `test_bundle.py` 的
输入及字节指纹测试与 `test_scorelang.py` 的 33 项语义/CLI 测试）。

```bash
python3 bundle.py                 # 资料清单和源行数（并经 manifest 指纹校验）
python3 bundle.py --source        # 查看原文
python3 -m scorelang demo         # 一键跑完整合成演练，打印中文报告并写出工件
python3 score.py demo             # 等价入口
```

`demo` 会写出：

- `out/report.json`：完整机器可读更正报告（编译产物、代数审计、逐事件处理、
  三阶段榜单、归因、反事实、分段校验、事件顺序收敛、领取台账）；
- `out/redemption-ledger.json`：办理后的回执台账。

## 命令行

```bash
# 代数声明审计（默认读 examples/source.txt，并自动采用 scenario.algebra_checks）
python3 -m scorelang audit examples/source.txt
python3 -m scorelang audit examples/source.txt --strict   # 发现伪声明时退出码 3

# 编译为带分段分析的产物 JSON
python3 -m scorelang compile examples/source.txt -o out/compiled.json

# 多种分段一致性（初始四场 + 最终五场）
python3 -m scorelang segments examples

# 装入任意同结构项目目录，跑全流程；--json 输出 JSON，-o 落盘报告
python3 -m scorelang run examples --output out/report.json

# 回执办理：issue / claim（对 scenario.redemption 台账操作）
python3 -m scorelang redeem examples --token K2 --action claim
```

`run`/`demo` 默认在内存中把 K2（D 的未发放令牌）执行 `issue → claim`，
演示“独立名次仍可兑现”；`run --no-redemption-actions` 只呈现台账原状。

## 语言参考

源码是每行一条语句的 UTF-8 文本，`#` 后为注释。

```text
record Match(id: str, home: team, away: team, home_score: int, away_score: int)
# 花括号形式同样支持：record Book { token: str, team: team, claimed: bool }

score pts = sum(win ? 3 : draw ? 1 : 0)          # 可合并的逐记录求和
fold momentum = (prior + result) / 2 associative # 带代数声明的步进折叠
rank by pts then opponent_pts then fair_play     # 字典序同分比较链
publish only complete matches                    # 只计完赛
require matches >= 2                             # 可选：场次门槛（可与上句合并）
```

表达式支持数字（按 `Fraction` 精确解析，除法为精确分数）、`+ - * /`、
比较与 `and/or/not`、三元 `? :`、`sum(...) / count() / max() / min()`。
逐队求值比赛记录时绑定 `win/draw/loss`、`goals_for/goals_against`、
`opponent` 以及记录字段（`home_score/away_score` 等）。比较键可带
`asc/desc`（默认数值降序）；前键相等才继续比较后键，完全同键则并列名次。

## 分段执行模型

编译器对每个声明给出 `segment_safe` 判定：

| 声明 | 合并形态 | 任意分组一致 | 执行位置 |
| --- | --- | --- | --- |
| `score pts = sum(...)` | 局部和 `+`，单位 0，结合且交换 | 是 | 各记分机求局部汇总，合并端相加 |
| `rank` 的 `pts` 键 | 引用可合并汇总 | 是 | 分段局部值 + 合并 |
| `rank` 的 `opponent_pts` 键 | 对手当前有效总分 + 比赛关系图 | 否（局部值无意义） | 必须在合并全部局部汇总与比赛边的全局端点计算 |
| `rank` 的 `fair_play` 键 | 外部静态表 | 是（按队取值） | 随项目装入 |
| `fold momentum = (prior+result)/2 associative` | 有序平均折叠 | **声明被反例证伪** | 只在有完备次序的端点执行 |

对植入的伪声明，审计给出的原语是 `momentum.step = (prior + result) / 2`，
场景 `algebra_checks` 提供两个具体反例：

- 组合 `[1, 0, 3]`：`f(f(1,0),3) = 7/4`，而 `f(1,f(0,3)) = 5/4`；
- 组合 `[3, 1, 0]`：`1 ≠ 7/4`；
- 枚举还找到最小反例 `[0,0,1]`：`1/2 ≠ 1/4`。

因此 `momentum` 不得参与任意分组合并；它（以及任何确需固定次序的指标）
在具备完备记录次序的端点计算。反例核验对 `commutative` 声明同样适用
（测试中用 `fold diff = prior - result commutative` 演示了 `[0,1]` 的
`-1 ≠ 1`）。

`segments` 命令用五种以上分组策略（单机全量、`partitions` 原分批、
逆序分批、单场分段、交叉配对，以及最终五场的额外分组）核对榜单指纹；
并复现“每台机器只排自己分组”的错误结果作为对照：

- 初始 `partitions=[[m1,m4],[m2,m3]]` 下，错误局部榜为
  P1 `C > A > B`、P2 `D > C > A`；
- 正确路径下所有分段策略的合并榜与单机榜指纹完全一致。

## 合成场景的确定结果

事件按 `scenario.json > events` 顺序回放：m2 重复重送幂等忽略；
m4 的 `discipline_revoked/C` 与判罚事实 `P4(m4,C,delta=-1)` 核对一致后
取消扣分；m5 先 `pending D` 后 `final D 0:1 E`；m4 比分由 `0:1`
（B 0-C 1）更正为 `1:0`（B 1-C 0）。

**rev=1 原裁决复查（含当时有效的 P4）**：`C > D > A > B`，C 第 1 名，
与 `issued[0]`（rev=1, place=1, C, K1 claimed）及回执台账一致。

**m4 更正后、m5 完赛前的暂定榜（完赛口径）**：`B > D > C > A`。
此时 A/B/C/D 积分同为 3、对手积分同为 6，由 `fair_play` 分出
B(3) > D(2) > C(1) > A(0)；但 D 的 `pts/opponent_pts` 与 A/C 的
`opponent_pts` 依赖未完成的 m5 组，B/D 先后不能最终宣布
（报告 `undecided_distinction` 给出逐队依赖）。

**最终更正榜（全部完赛，可宣布）**：

| 名次 | 球队 | pts | opponent_pts | fair_play |
| --- | --- | --- | --- | --- |
| 1 | D | 3 | 9 | 2 |
| 2 | B | 3 | 6 | 3 |
| 3 | C | 3 | 6 | 1 |
| 4 | A | 3 | 6 | 0 |
| 5 | E | 3 | 3 | 0 |

归因要点（报告 `correction_diff.change_rows` 含完整结构化条目）：

- **C：1 → 3**。m4 更正使 C 对 B 的胜变负、比赛积分 6→3，失去单独领先
  （比赛原因 m4）；同组内由 `fair_play`（C=1 低于 B=3、D=2）定在第 3，
  D 则凭 m5 补齐后的 `opponent_pts=9` 越过同组（决胜项 opponent_pts）。
  反事实显示若 P4 扣分未取消，C 有效积分仅 2，最终会落到第 5——
  判罚取消经核对生效是其保留第 3 的前提。
- **D：2 → 1**。m5 完赛本身 D 告负（积分仍为 3），但为 D 增加第三个
  对手 E（E 有 3 分），`opponent_pts` 6→9，在与 B 的同分比较中由
  `opponent_pts` 分出第 1。
- **B：4 → 2**。m4 更正带来胜场（积分 0→3，比赛原因 m4）；在同分群中
  `fair_play=3` 最高，先居暂定第 1，m5 后被 D 的对手积分超过，列最终第 2。
- **A：3 → 4**。m4 更正把 A 推入四人同分组，`fair_play=0` 最低。
- **E：新入榜第 5**，由 m5 完赛产生（3 分；对手积分 3）。

五种事件到达排列（含逆序与交错顺序）重放得到同一最终指纹；五种以上
分段策略得到同一最终榜。

## 领取与更正办理

台账以 `redemption` 与 `issued` 为准做一致性核对，状态机为
`unissued → issued → claimed`（`claimed` 终态，重复领取幂等）。

- `K1 / C / claimed` 对应 rev=1 第 1 名的已兑现纪念品：更正后 C 虽降至
  第 3，回执仍按原裁决 honored，**不追回、不把 K1 转交给新冠军 D**；
- `K2 / D / unissued` 对应最终冠军 D 的独立名次令牌，`demo`/`run`
  实际执行 `issue K2 → claim K2`，办理后 D 凭回执兑现；
- 未知令牌、错队发放、已领取再发放都会抛出 `RedemptionError`（CLI 退出码 2）。

## 代码结构

```text
scorelang/
  dsl.py          # 词法、递归下降解析、AST 与 Fraction 精确求值
  values.py       # 精确数值、规范 JSON、指纹
  algebra.py      # 结合/交换声明核验、供给检验与反例搜索
  compiler.py     # 编译产物与分段适用性分类、编译指纹
  records.py      # 类型记录、比赛/判罚事实、交换包装载（复用 bundle 指纹）
  engine.py       # 汇总/对手汇总/字典序排名/未定名次/分段合并/结果枚举
  scenario.py     # 事件溯源回放与逐阶段快照
  attribution.py  # 名次变化的比赛/决胜项归因与反事实榜
  redemption.py   # 回执台账状态机与不转移规则
  pipeline.py     # 端到端报告装配
  render.py       # 中文文本报告
  cli.py          # audit/compile/segments/run/demo/redeem
  __main__.py     # python3 -m scorelang
score.py          # python3 score.py 入口
test_scorelang.py # 33 项单元/集成/CLI 测试
```

## 扩展到“下一组规则与赛事输入”

把任意同结构目录（含 `source.txt`、`scenario.json`，可选 `manifest.json`
指纹）作为参数传给 `python3 -m scorelang run <目录>` 或 `segments <目录>`
即可；新规则可以声明更多 `record` 类型、`sum` 汇总与比较链，编译器会重新
给出每个汇总的分段安全判定，伪代数声明仍会被反例拦截。需要更严格的
场次门槛时在源码加 `require matches >= N`，不足场次的球队名次会输出为
`undecided` 并附原因。

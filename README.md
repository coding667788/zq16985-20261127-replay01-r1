# closingbell

离线审阅工位的短时权限重放/校对工具。输入是合成 JSON 事件记录；工具在所有合法全序上重放登录、心跳、到期、锁定/解锁、工位重装和访问，判断每条访问是：

- `always_allow`：所有合法全序均允许；
- `always_deny`：所有合法全序均拒绝；
- `ambiguous`：存在允许与拒绝两种合法全序。

并为允许/拒绝结果分别给出字典序最小的合法事件 ID 全序见证。

只使用 Windows 上的 Python 3.12 标准库。

## 运行

```powershell
python -m closingbell examples\repeated_heartbeats.json
python -m closingbell examples\reload_generation.json --compact
python -m closingbell examples\overlapping_locks.json -o report.json
type case.json | python -m closingbell -
```

也可以使用根目录包装脚本：

```powershell
python closingbell.py case.json
python closingbell_cli.py case.json
```

参数：

- 第一个参数为 JSON 文件；省略或为 `-` 时从 stdin 读取。
- `-o/--output`：把 JSON 报告写入文件。
- `--compact`：输出压缩 JSON。
- `--check`：分析成功但不存在合法全序时退出码为 `1`；JSON 仍输出到 stdout。
- JSON 解析/读取失败返回退出码 `2`。普通分析（包括 `legal: false`）默认返回 `0`，便于批处理读取报告。

## 测试

```powershell
python -m unittest discover -s tests -v
```

测试中的小图会用 `closingbell.bruteforce.brute_force_document` 逐个递归枚举全部合法拓扑/重放顺序，并校对：

- 允许/拒绝的存在性；
- 见证确实在枚举到的合法全序集合中；
- 见证是对应结果中字典序最小的事件 ID 序列；
- 全局字典序最小合法全序正确。

专门覆盖：

- 工位重装并递增席位世代；
- 两个同时存在的员工/工位锁定，解锁其中一个；
- 重复/连续心跳和旧编号到期；
- 锁定期间登录被拒后重放继续；
- 时间戳不产生顺序边；
- 环和不可能满足的续期编号冲突。

## 输入格式

顶层：

```json
{
  "case_id": "示例",
  "initial_generation": 1,
  "initial_generations": {"WS-1": 1},
  "precedence": [["event-a", "event-b"]],
  "sources": [
    {"id": "WS-1", "kind": "station", "station_id": "WS-1", "events": []},
    {"id": "desk", "kind": "approval", "events": []}
  ]
}
```

也支持扁平 `{"events": [...]}`：用事件的 `source`/`source_id` 分组，组内按数组顺序或 `seq` 排序。`sources` 还可以写成 `{"ws-1": [...], "desk": {"events": [...]}}` 映射，或直接把 source 数组作为顶层 JSON。

### 顺序规则

合法全序必须满足：

1. 每个 source 内事件数组的先后顺序；
2. 顶层 `precedence`、`edges`、`order`；
3. 事件自身的 `after`、`requires`、`depends_on`、`before`；
4. 语义先决条件：
   - 心跳/到期引用的登录必须先发生；
   - 解锁引用的锁定必须先发生；
   - 到期必须等到确实生成了它引用的续期编号后才合法；
   - 重装必须能从当前世代逐代 `+1`。

`at`、`timestamp`、`ts` 等时间字段只是备注，不会添加任何顺序边；到期只由 `expiry` 事件触发。

事件 ID 的字典序按 Python/Unicode 字符串字典序。若希望数字编号与字典序一致，请使用零填充 ID，例如 `e01`、`e02`、`e10`。

## 事件字段

字段名提供常见别名；下列为推荐写法。

### `login`

```json
{
  "id": "L1",
  "type": "login",
  "employee_id": "E-1",
  "station_id": "WS-1",
  "session_id": "S-1",
  "generation": 1,
  "permissions": ["door.lab"]
}
```

- 会话绑定稳定员工 ID、工位和席位世代。
- 初始续期编号为 `0`，`generators[0]` 是登录事件。
- 权限可直接由 `permissions`/`rights` 给出，也可来自工位名单和岗位快照。
- 若当前存在匹配员工、工位或世代锁定，登录事件仍合法重放，但创建一个未接受/无活性的会话记录，结论为拒绝；后续心跳无效果，访问拒绝。
- 若登录世代不是工位当前世代，同样记为拒绝且会话不活。

### `heartbeat`

```json
{"id": "H1", "type": "heartbeat", "session_id": "S-1"}
```

会话活着时，续期编号从 `k` 增加到 `k+1`，并记录本次心跳为新编号的生成事件。心跳不重新读取岗位/权限快照。会话已终止或登录被拒时，事件仍合法，但不改变状态。

### `expiry`

```json
{"id": "X1", "type": "expiry", "session_id": "S-1", "renewal": 1}
```

- `renewal`/`renewal_number` 是它引用的续期编号。
- 只有该编号已经由登录或一次有效心跳生成后，到期事件才进入可选事件集合。
- 仅当会话仍活着且当前续期编号仍等于引用编号时，才终止会话；引用旧编号的迟到到期无效果。

### `access`

```json
{
  "id": "A1",
  "type": "access",
  "session_id": "S-1",
  "permission": "door.lab"
}
```

有显式 `session_id` 时核对该会话；也可用 `employee_id` + `station_id`（可选 `generation`）匿名匹配。没有活会话、会话被锁定/到期/重装终止、或缺少权限，均为 `false`。

访问事件本身不改变重放世界。与心跳不同，访问的 `session_id` 是关联键而不是强制的 happened-after 边：若没有额外 `after: ["L1"]`，访问可以排在登录之前，此时按“没有活会话”拒绝。需要固定登录先于访问时，请在 source 中这样排列，或写 `"after": ["L1"]`。

多个权限可用 `"permissions": ["a", "b"]`，默认要求全部满足；`"match": "any"` 时任一满足即可。权限 `"*"` 是通配权限。

### `lock` / `unlock`

员工锁：

```json
{"id": "K1", "type": "lock", "lock_id": "lock-e1",
 "target_type": "employee", "employee_id": "E-1"}
```

工位锁：

```json
{"id": "K2", "type": "lock", "target_type": "station", "station_id": "WS-1"}
```

席位世代锁：

```json
{"id": "K3", "type": "lock", "target_type": "generation",
 "station_id": "WS-1", "generation": 2}
```

锁定发生时立即终止所有匹配的活会话，并保持有效直到对应 `unlock`。两个同目标或不同目标的锁可以同时有效；一次解锁只把 `lock_id`/`lock_ref` 明确引用的那一次锁定置为无效，不清理其他锁，也不恢复已终止会话。重复解锁同一把锁是合法无操作。

### `reload`

```json
{"id": "R1", "type": "reload", "station_id": "WS-1",
 "from_generation": 1, "to_generation": 2}
```

如果省略 `from_generation`，只要求目标世代为当前世代 `+1`；如果省略 `to_generation`，则自动递增一。不能逐代递增的重装在该前缀不可执行；若任何合法前缀都无法满足，报告 `no_legal_total_order`。重装会终止该工位原有活会话，但不会删除历史。

### `roster` 与 `role_snapshot`

工位名单：

```json
{
  "id": "Roster1",
  "type": "roster",
  "station_id": "WS-1",
  "roster_id": "roster-v3",
  "entries": [
    {"employee_id": "E-1", "roles": ["cashier"]}
  ]
}
```

岗位快照：

```json
{
  "id": "Roles1",
  "type": "role_snapshot",
  "roles": {"cashier": ["door.lab", "register.open"]}
}
```

登录时若有显式 `roster_ref`/`role_snapshot_ref`，使用对应不可变快照；否则使用该工位当前名单和工位/全局当前岗位快照。登录后权限元组固定，后续快照或心跳不会更新它。

## 输出格式

```json
{
  "schema_version": "closingbell/v1",
  "case_id": "...",
  "status": "ok",
  "legal": true,
  "lexicographically_smallest_legal_order": ["L", "H1", "H2", "X", "A"],
  "accesses": [
    {
      "id": "A",
      "verdict": "ambiguous",
      "allow_possible": true,
      "deny_possible": true,
      "witness_allow": ["L", "H1", "H2", "X", "A"],
      "witness_deny": ["L", "H1", "X", "A", "H2"],
      "witnesses": {"allow": ["..."], "deny": ["..."]}
    }
  ],
  "conflicts": []
}
```

不存在合法全序时：

```json
{
  "status": "conflict",
  "legal": false,
  "conflicts": [
    {"code": "precedence_cycle", "cycle": ["A", "B", "A"]},
    {"code": "no_legal_total_order", "deadlocks": []}
  ]
}
```

输入结构错误返回 `status: "conflict"` 或 CLI 的 `status: "input_error"`，并在 `conflicts` 中列出问题。

## 实现与规模策略

核心代码：

- `closingbell/engine.py`：解析、静态先后图/环检测、不可变重放世界、记忆化前缀状态和字典序见证 DP。
- `closingbell/bruteforce.py`：小图逐个枚举全部拓扑/重放顺序的测试预言机。
- `closingbell/cli.py`、`closingbell/__main__.py`：JSON CLI。
- `examples/*.json`：合成事件。
- `tests/test_closingbell.py`：枚举校对和专题覆盖。

每个前缀状态由“各 source 游标压缩成的混合进制整数 + 规范化世界状态”唯一表示。不同交错若到达相同游标和相同重放世界，会共享同一个后继 DP 状态，而不是分别列出全部全序。访问不改变世界；世界中保存会话活性、当前续期编号、每个编号的生成事件、有效锁、世代和快照。

字典序见证通过记忆化搜索得到：在每个状态按事件 ID 排序候选事件，只选择能够完成目标结果的最小 ID 分支。因此返回的是完整合法全序中的字典序最小值，而不是局部贪心到死路的顺序。

## 设计上的明确取舍

- 被拒绝的登录也保留为不可活的会话记录，使后续心跳/访问可以合法重放并确定性地无效果/拒绝。
- 访问的 `session_id` 默认只做关联，不强制 happened-after；这对应“没有活会话的访问拒绝，合法重放继续”。若业务要求访问必须在登录记录之后，请加 `after` 或利用 source 内顺序。
- 无法解析的心跳/到期/锁定引用属于输入冲突；访问引用不到会话则按无活会话拒绝。

# 模拟引擎（示例世界测试版）

只用 Python 3.11 以上的标准库，不需要安装任何东西。所有命令都在 `sim/` 文件夹里运行。

## 跑一次

```
cd sim
python3 -m worldsim run --out runs/我的一次 --seed 42 --years 5 --model fake
python3 -m worldsim report --run runs/我的一次
open runs/我的一次/site/index.html
```

- `--model none`：只跑代码规则，没有人做决定（最快，用来看经济和生老病死）。
- `--model fake`：假模型，按规则写死的决定，不联网、不花钱。
- `--model openai`：任何 OpenAI 兼容接口（DeepSeek、Kimi、OpenAI、OpenRouter 都行），先设三个环境变量：

```
export WORLDSIM_API_BASE=https://api.deepseek.com
export WORLDSIM_API_KEY=你的key
export WORLDSIM_MODEL=deepseek-chat
python3 -m worldsim run --out runs/deepseek-1 --seed 42 --years 1 --model openai
```

- `--model anthropic`：Claude，设 `ANTHROPIC_API_KEY` 和 `WORLDSIM_MODEL`。
- `--arch 1|2`：引擎架构。2 是新的（岔路口按重要度筛、人物小传、分层时间，见 `docs/迁移计划.md`），`config.json` 默认 2；1 留着重放旧存档和做对比。
- `--trend 甲|乙|丙`：山外的世界大势（王朝初立、鼎盛渐衰、乱世，各带仙缘渐起），见 `world/example/trends.json` 和 `docs/世界大势.md`。不加就是原来没有大势的村子。三种的假模型对比见 `docs/三种大势对比-假模型30年.md`。

真模型接口写好了，但还没有用真 key 测过。每年 36 旬、每旬最多 8 次调用，一年约 288 次。

## 检查能不能一字不差地复现

```
python3 -m worldsim replay --from runs/我的一次 --out runs/我的一次-重放
```

重放只读 `replies.jsonl` 里保存的模型回复，不调用任何模型；最后比较两次的历史哈希。
如果某一旬给模型的输入和当初不一样，会直接报“历史分叉”。

## 测试

```
python3 -m unittest -v
```

## 每次运行产出什么

| 文件 | 内容 |
|---|---|
| `world.db` | SQLite 数据库，唯一的事实来源（不进 git，可以随时重跑出来） |
| `replies.jsonl` | 每一个模型回复，附输入的哈希 |
| `run.json` | 种子、年数、用时、历史哈希、事件统计 |
| `chronicle.md` | 编年史：年度总览加转折点大事记 |
| `people_worth_following.md` | 值得关注的五个人和他们面临的抉择 |
| `site/` | 本地网页：地图、走势图、时间线、完整日志、每人一页 |

## 代码在哪

| 文件 | 管什么 |
|---|---|
| `worldsim/db.py` | 数据库结构、历史哈希 |
| `worldsim/load.py` | 从 `world/example/*.json` 建库 |
| `worldsim/systems.py` | 天气、收成、粮价、收入、买粮、吃饭、债务、义仓、移动、消息传播 |
| `worldsim/life.py` | 婚嫁、生育、生病、死亡、丧葬、继承、分家、成年、外来者、仙人踪迹 |
| `worldsim/actions.py` | 20 种行动：花费、地点、要知道什么、是否敌对、怎么结算 |
| `worldsim/minds.py` | 挑关键人物、只给他看他知道的、拦截、降智测试 |
| `worldsim/models.py` | 假模型、重放、记录、真模型接口 |
| `worldsim/engine.py` | 每一旬的顺序、运行和重放 |
| `worldsim/report.py`、`site.py` | 编年史、值得关注的人物、网页 |

## 12月24日晚的改动

- 两层：人性层在 `worldsim/nature/`（任何世界通用），村子这层皮在其余文件，见 `docs/layers.md`。
- 平时的事由代码按性格和处境定，只有人生岔口才问模型，一旬的岔口合成一次问（`config.json` 里 `"decision_mode": "all"` 可以改回每个人都问）。
- `run.json` 的 `ai_usage`：AI 调用次数、岔口数、代码定的决定数、按字数估算的 token（不是账单），也按年分开。
- 测试步骤和常见问题清单见 `docs/测试模板.md`；换模型的打算见 `docs/迁移计划.md`；世界意志的接口在 `worldsim/worldwill.py`，等 Lue 定义。
- `runs/seed42-claude-30y` 是 12月24日用旧规则让 Claude 做决定跑的三十年，Lue 在第十七年叫停，只留作参考（新代码不能重放它）。

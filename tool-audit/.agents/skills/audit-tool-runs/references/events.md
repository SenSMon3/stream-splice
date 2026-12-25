# 事件记录

每行一条 JSON。用同一运行内共享的毫秒刻度，顺序可以打乱。

| 字段 | 含义 |
| --- | --- |
| run | 一次运行的标识，每次运行单独计时 |
| agent | 同一运行里的任务实例，省略时取 default |
| call | 一次逻辑调用的标识，重试沿用同一个值 |
| tool | 工具名称 |
| attempt | 从 1 开始的整数。不同尝试必须有不同的编号 |
| ms | 非负整数，单位为毫秒 |
| event | start、timeout、ok、error 或 cancelled |
| event_id | 可省略。采集端重复投递同一事件时沿用原值，在 run 和 agent 内唯一 |

~~~json
{"run":"r1","agent":"writer","call":"save-4","tool":"save","attempt":1,"event":"start","ms":340}
~~~

把日志系统的请求编号放在 call，把每次发起的编号放在 attempt。只有当业务定义明确时才能把两个调用当成一次重试。不同 Agent 都叫了一次相同工具，或者参数一样，都不足以说明它们是同一件事。

timeout 表示客户端等不下去了，仍可能有稍后的结果。只有一条 start 和一条 ok、error 或 cancelled 才能确定区间。缺一端、时间倒流或同一尝试出现多次开始或终态都会单独列出，计入 untimed。区间按左闭右开计算。

event_id 一致且这些调度字段一致时只收一次。相同 event_id 指向不同事件会中止，行号指向输入文件中的实际行。不要把参数、密钥或输出正文放进标识符。需要分享报告时加 --private 隐藏名称。

PROFILE = {"title": "榆影报库·微缩卷帧更正", "summary": "榆影报库的 6 人数字化组把旧报微缩卷的换帧与撤帧通知同步到逐版查帧服务，并可回放上游追补而不复活已撤底片。",
           "direction": "增量索引、撤帧与纠错回卷", "object": "旧报纸微缩卷的版面槽位、纠错帧和重放墓碑", "outcome": "可扫描的报期版面帧、前后帧校勘依据及撤帧回执",
           "workflow": ["08:30 接收《榆岸晚报》R18 卷帧顺序表。", "09:00 查找第三版的不连续底片。", "09:10 校勘员补录错接的 R18-053 帧。", "09:30 两名校勘员核对跨帧冲突。", "10:00 从乱序回放撤帧通知并忽略旧重试。", "10:15 对照版次查找可用重扫帧。"]}
RECORDS = [
    {"id":"P-003", "kind":"page", "paper":"elm-evening", "issue":"1964-10-03", "edition":"city", "page":3, "frame":"R18-052", "sequence":12, "state":"indexed", "heading":"渡埠公示", "priority":1},
    {"id":"P-003B", "kind":"page", "paper":"elm-evening", "issue":"1964-10-03", "edition":"city", "page":3, "frame":"R19-110", "sequence":3, "state":"indexed", "heading":"渡埠公示", "priority":2},
    {"id":"P-004", "kind":"page", "paper":"elm-evening", "issue":"1964-10-03", "edition":"city", "page":4, "frame":"R18-053", "sequence":2, "state":"indexed", "heading":"天气和潮汐", "priority":1},
    {"id":"P-083", "kind":"page", "paper":"elm-evening", "issue":"1964-10-03", "edition":"late", "page":3, "frame":"R22-016", "sequence":1, "state":"indexed", "heading":"车辆时刻", "priority":1},
    {"id":"P-999", "kind":"page", "paper":"elm-evening", "issue":"1964-10-03", "edition":"city", "page":8, "frame":"R18-999", "sequence":8, "state":"withdrawn", "heading":"", "priority":2},
]
POLICY = {"papers":["elm-evening"], "editions":["city","late"], "max_candidates":6, "reels":{"R18":120,"R19":160,"R22":130}}
OTHER_POLICY = {**POLICY, "max_candidates":4}
Q = {"paper":"elm-evening", "issue":"1964-10-03", "edition":"city", "page":3}
DEMOS=[(Q,"P-003"), ({**Q,"edition":"late"},"P-083"), ({**Q,"page":4},"P-004"), ({**Q,"page":8},None)]
COMMANDS={"apply_corrigenda":"提交按槽位流水号定序的更正集合，可原子互换两个帧位。", "withdraw_frame":"凭更高流水号从当前查帧撤去一页，并保留墓碑。"}

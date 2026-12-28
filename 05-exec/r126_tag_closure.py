# -*- coding: utf-8 -*-
r'''r126_tag_closure.py -- 第 9 类失败层「Tag 闭包」常驻读数（r126 新立）。

存在理由（r126 一手）：
  r120 立了第 8 类失败层 = L0 域过滤（域失配 ⇒ 期望件结构上不在 BGE 搜索范围）。
  r126 在实测 7 条 REAL_MISS 时发现**同族但更靠前的一层**：`unified_router` 的
  `bge_recall` 里有一段「tag_hits 非空 ⇒ 只在 tag 命中的 skill 内搜索」，
  于是**tag 判错一个，期望件连 BGE 的边都碰不到** —— 比域过滤更早、影响面更窄但更致命。

  一手实例：`同步技能` → `tag_filter` 判给 `cross-platform-agent-sync`；
  而 BGE 原始相似度里 `A-skill-manager` 是**第 1 名（0.5619 vs 0.5468）**、
  经 `ensemble_rerank` 后差距拉大到 0.7371 vs 0.5945 —— 期望件在语义上明显更强，
  却因 tag 闭包**结构上不可达**。语料改造对这类条目**完全无效**（连 oracle 语料都进不了候选集）。

本件读三面（全部只读焚诀 eval，不写任何派生产物）：
  ① reachable_n   —— 期望件是否在「tag 命中 ∪ 域内」的可搜索面内
  ② raw_rank     —— 期望件在**无过滤**原始 BGE 相似度里的排名（1 = 语义上本该命中）
  ③ tag_trap     —— 被 tag 闭包挡住的条目（reachable=False 但 raw_rank 很小 ⇒ 纯 tag 误判）

用法: python 05-exec/r126_tag_closure.py --json 06-benchmark/tag_closure_r126_2026-10-20.json
退出码: 0 完成 / 2 输入面不可用（R247 禁按 0 记绿）
'''
import argparse
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import _lib  # noqa: E402  (同目录共用库：路径解析单一来源)
FW = _lib.FENJUE_ROOT
EVAL = _lib.FENJUE_EVAL


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--json', dest='out')
    ap.add_argument('--top', type=int, default=10, help='报告 tag_trap 时取前 N 条')
    args = ap.parse_args()

    sys.path.insert(0, EVAL)
    os.environ['FENJUE_ROUTE_TRACE'] = '0'
    try:
        import numpy as np
        import bge_onnx_engine
        import bge_layer
        import unified_router as R
    except Exception as e:  # noqa: BLE001
        print('[TAGCLOSE] FATAL 判据面不可用: %r' % (e,))
        return 2

    try:
        sk = json.loads(io.open(os.path.join(EVAL, 'bge_fullbody_skills.json'),
                                  encoding='utf-8').read())
        emb = np.asarray(np.load(os.path.join(EVAL, 'bge_fullbody_embeddings.npy'),
                                     mmap_mode='r'), dtype='float32')
        enc = bge_onnx_engine.BgeOnnxEncoder()
    except Exception as e:  # noqa: BLE001
        print('[TAGCLOSE] FATAL 语料面不可用: %r' % (e,))
        return 2

    names = [s.get('name') if isinstance(s, dict) else s for s in sk]
    idx = {n: i for i, n in enumerate(names)}
    bge_layer._bge_emb = emb
    bge_layer._bge_skills = sk
    bge_layer._bge_model = enc
    bge_layer._BGE_PROBE_DONE = True
    bge_layer._bge_backend = 'onnx-sim'
    bge_layer._QEMB_CACHE.clear()

    # 题面 = 焚诀权威评分面里带 expected_skill 的全部题
    sets = [('layered', os.path.join(EVAL, 'layered_testset.json')),
            ('frozen', os.path.join(EVAL, 'frozen_blind_test.json'))]
    questions = []
    for sn, p in sets:
        if not os.path.isfile(p):
            continue
        tiers = json.loads(io.open(p, encoding='utf-8').read())
        for tier in tiers:
            for q in tier.get('queries', []):
                if q.get('expected_skill'):
                    questions.append({'set': sn, 'query': q['query'],
                                      'expected': q['expected_skill']})
    if not questions:
        print('[TAGCLOSE] UNVERIFIED 题面为空')
        return 2

    rows = []
    for it in questions:
        exp = it['expected']
        ei = idx.get(exp)
        nq = R.normalize_query(it['query'])
        dom = R.classify_domain(nq)
        tags = R.tag_filter(nq, dom)
        # r127 自抓（假红的根因）：原判定只建模 bge_recall 的**第一次**调用，
        # 漏了同一函数里的 L1.5「域限制兜底」union 合并（bge_layer.py:566-589）。
        # 该兜底在 `domain` 非空且首候选 < 0.55 时把全量 top-k 并进候选集 ⇒
        # 大量「tag 内没有期望件」的题**实际被兜底救回**。实测反例：
        #   `写项目交接文档` tag_hits 有 12 件但不含 A-project-handoff，
        #   而 route().top1 就是 A-project-handoff（dom='doc' 触发兜底，bge 全量 rank=1）。
        # 原判据说它不可达 ⇒ 假红，且据此提的「tag 闭包改 union」处方在沙箱里
        # 反而把 10 条里 3 条从命中改成不命中（10/10 → 7/10）。
        #
        # r127 修正 = 区分三种情形，且**只有无兜底可救时才算真闭包**：
        #   TAG  : tag 非空且期望件不在 tag 内 —— 但若 dom 非空，L1.5 兜底可能救 ⇒ 记 rescued
        #   DOMAIN: tag 空且域失配 —— 同样可能被兜底救
        #   OPEN : tag 空且域空 ⇒ 全量面，必可达
        # 「不可达」只统计**兜底也救不回**的情形（首候选 >= 0.55 或 dom 为空）。
        tag_has_exp = exp in set(tags or [])
        if tags:
            gate = 'TAG'
            # 兜底可救条件：dom 非空（触发 L1.5 的 `if domain`）且首候选分 < 0.55
            fallback_possible = bool(dom)
            reachable = tag_has_exp or fallback_possible
        elif dom:
            gate = 'DOMAIN'
            fallback_possible = True
            reachable = (ei is not None and sk[ei].get('domain') == dom)
        else:
            gate = 'OPEN'
            fallback_possible = False
            reachable = (ei is not None)
        # 无过滤原始排名
        raw_rank = None
        raw_score = None
        if ei is not None:
            v = np.asarray(enc.encode([nq]), dtype='float32')[0]
            sims = emb @ v
            order = np.argsort(-sims)
            raw_rank = int(list(order).index(ei)) + 1
            raw_score = round(float(sims[ei]), 4)
        # r127：对账用**实测**而非推断 —— 「是否真被 L1.5 兜底救回」只认 route() 的结果。
        # 推断（dom 非空即认为兜底可救）会把大量实际未救回的题算成可达 ⇒ 又一次假绿。
        try:
            _rt = R.route(it['query'], enable_memory=False) or {}
            _got = _rt.get('top1')
        except Exception:
            _got = None
        actually_hit = (_got == exp)
        rows.append({'set': it['set'], 'query': it['query'], 'expected': exp,
                     'gate': gate, 'reachable': reachable,
                     'rescued_by_l15': (not tag_has_exp) and fallback_possible and actually_hit,
                     'route_top1': _got,
                     'actually_hit': actually_hit,
                     'tag_hits': list(tags or []), 'domain': dom,
                     'raw_rank': raw_rank, 'raw_score': raw_score})

    closed = [r for r in rows if not r['reachable']]
    # r127 自抓：真闭包 = **实测未命中** 且原始 BGE 排名本该命中（<=5）。
    # 原版只看「不在 tag 内」⇒ 把被 L1.5 兜底救回的题也算成闭包 ⇒ 15 条假红，实测真闭包 0。
    traps = [r for r in rows if r['gate'] == 'TAG'
             and not r['actually_hit']
             and r['raw_rank'] is not None and r['raw_rank'] <= 5]
    rescued = [r for r in rows if r.get('rescued_by_l15')]
    doc = {'schema': 'tag-closure-r126-v1',
           'cmd': 'python 05-exec/r126_tag_closure.py --json <out>',
           'source': EVAL,
           'face': {'questions_n': len(rows),
                     'unreachable_n': len(closed),
                     'reachable_n': len(rows) - len(closed),
                     'tag_closed_n': len([r for r in closed if r['gate'] == 'TAG']),
                     'domain_closed_n': len([r for r in closed if r['gate'] == 'DOMAIN']),
                     'tag_trap_n': len(traps),
                     'rescued_by_l15_n': len(rescued),
                     'miss_n': len([r for r in rows if not r['actually_hit']]),
                     'reading': {
                         'tag_closed_n': '期望件不在 tag 命中集合内 ⇒ bge_recall 结构上搜不到它',
                         'tag_trap_n': '真闭包：实测未命中 且 原始 BGE 排名 <=5（r127 起改为实测口径）',
                         'rescued_by_l15_n': 'tag 内没有期望件、但被 L1.5 域限制兜底 union 救回（r127 新增）',
                         'miss_n': '实测未命中总数（对账口径，与 route() 直接一致）',
                         'domain_closed_n': '域失配（第 8 类失败层，r120 已立常驻面）',
                     }},
           'tag_trap': traps[:args.top],
           'unreachable': [r for r in closed if r['gate'] == 'TAG'][:args.top],
           # r127：rows 落盘是复核必需 —— 上一轮产物只有 face 汇总与两个截断列表，
           # 导致「真闭包到底几条」无法离线复算，只能重跑工具。rows 给全量逐条读数。
           'rows': rows}
    if args.out:
        with io.open(args.out, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
    fa = doc['face']
    print('[TAGCLOSE] 题面=%d 可达=%d 不可达=%d（tag %d / domain %d） tag_trap=%d'
          % (fa['questions_n'], fa['reachable_n'], fa['unreachable_n'],
             fa['tag_closed_n'], fa['domain_closed_n'], fa['tag_trap_n']))
    for t in traps[:args.top]:
        print('  TRAP %-34s exp=%-24s raw_rank=%s' % (t['query'][:32], t['expected'], t['raw_rank']))
    if args.out:
        print('[TAGCLOSE] JSON -> %s' % args.out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
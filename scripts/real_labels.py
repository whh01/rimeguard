"""Additional source-reviewed sites on the pinned snapshots. See docs/REAL_LABELS.md."""

Site = tuple[str, int, int, str]


def _sites(module: str, rule: str, *positions: tuple[int, int]) -> set[Site]:
    return {(module + ".lua", line, column, rule) for line, column in positions}


ICE_EXTRA = (
    {
        ("number_translator.lua", 148, 9, "NIL_CALL"),
        ("select_character.lua", 45, 39, "NIL_OP"),
    },
    {
        *_sites("cold_word_drop/logger", "NIL_CALL", (25, 9), (26, 9)),
        *_sites("cold_word_drop/processor", "NIL_CALL", (40, 2), (41, 2), (42, 2), (44, 2)),
        *_sites("select_character", "NIL_DEREF", (29, 53)),
        *_sites("select_character", "NIL_CALL", (33, 29), (35, 29)),
        *_sites("lunar", "NIL_CALL", (51, 24), (72, 33)),
        *_sites("lunar", "NIL_OP", (66, 21), (73, 8), (78, 23)),
        *_sites("unicode", "NIL_CALL", (15, 31)),
        *_sites("unicode", "NIL_OP", (19, 21), (21, 12), (27, 12), (29, 44)),
        *_sites("search", "NIL_OP", (211, 29)),
        *_sites("search", "NIL_CALL", (218, 25)),
    },
)

WANXIANG_EXTRA = (
    {("wanxiang/super_replacer.lua", 351, 17, "NIL_CALL")},
    {
        *_sites("wanxiang/auto_phrase", "NIL_DEREF", (9, 9)),
        *_sites("wanxiang/auto_phrase", "NIL_CALL", (15, 26), (20, 26), (25, 26), (30, 26)),
        *_sites("wanxiang/force_upper_aux", "NIL_CALL", (174, 30)),
        *_sites("wanxiang/force_upper_aux", "NIL_DEREF", (176, 65)),
        *_sites("wanxiang/key_binder", "NIL_CALL", (293, 12)),
        *_sites("wanxiang/set_input_types", "NIL_CALL", (8, 31), (19, 31), (27, 9)),
        *_sites("wanxiang/wanxiang", "NIL_CALL", (228, 9), (254, 17), (262, 5)),
        *_sites("wanxiang/input_statistics", "NIL_CALL", (87, 21), (90, 25), (92, 17), (97, 9)),
        *_sites("wanxiang/super_tips", "NIL_CALL", (49, 26), (54, 24), (57, 26), (88, 25)),
        *_sites("wanxiang/super_symbols", "NIL_CALL", (64, 17)),
        *_sites("wanxiang/super_symbols", "NIL_OP", (166, 87)),
        *_sites("wanxiang/super_comment_preedit", "NIL_CALL",
                (91, 17), (95, 24), (96, 24), (97, 39), (98, 27), (99, 24)),
        *_sites("wanxiang/super_lookup", "NIL_OP", (211, 49), (1536, 60)),
        *_sites("wanxiang/super_lookup", "NIL_DEREF",
                (1506, 73), (1507, 17), (1510, 92), (1530, 21)),
        *_sites("wanxiang/shijian", "NIL_OP", (2475, 53), (2488, 16)),
        *_sites("wanxiang/shijian", "NIL_CALL", (2490, 45)),
        *_sites("wanxiang/super_processor", "NIL_CALL", (280, 34), (283, 32), (614, 21)),
        *_sites("wanxiang/super_processor", "NIL_DEREF", (199, 39), (602, 22), (605, 27), (616, 22)),
        *_sites("wanxiang/super_english", "NIL_DEREF", (790, 17)),
        *_sites("wanxiang/super_calculator", "NIL_OP", (2797, 45)),
        *_sites("wanxiang/super_calculator", "NIL_DEREF", (3158, 9), (3159, 9)),
        *_sites("wanxiang/super_replacer", "NIL_CALL", (242, 18), (247, 29), (519, 25), (959, 49)),
        *_sites("wanxiang/super_replacer", "NIL_DEREF",
                (280, 12), (537, 43), (541, 33), (542, 33), (955, 24),
                (1503, 33), (1506, 33), (1545, 27), (1546, 25), (1547, 27), (1559, 22)),
        *_sites("wanxiang/super_replacer", "NIL_OP",
                (1515, 52), (1526, 32), (1543, 26), (1558, 16)),
    },
)

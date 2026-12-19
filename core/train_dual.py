# -*- coding: utf-8 -*-
"""精简替身：dual_engine 只用到 SUCCESS_FEATS 这一个常量。
原训练脚本 train_dual.py 依赖 pandas/scipy，skill 运行时不需要，故不搬运。
字段顺序必须与模型训练时一致。"""
SUCCESS_FEATS = [
    "edu_gap", "edu_u", "edu_r", "year_gap", "work_y", "need_y",
    "city_hit", "live_hit", "type_hit", "title_hit",
    "want_min", "want_max", "jd_min", "jd_max", "is_managerial_num",
    "cos", "word_cover", "exp_len", "desc_len",
    "require_nums",
]

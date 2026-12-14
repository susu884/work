"""한국어 리뷰 → 속성 9개 → xgb.pkl → 국가별 평균 예측 만족 확률
같은 폴더에 xgb.pkl, attribute_keywords.json 필요
실행: python predict_export.py reviews.txt   (한 줄에 리뷰 1건)
"""
import json
import re
import sys
from pathlib import Path

import joblib
import pandas as pd
from kiwipiepy import Kiwi

BASE = Path(__file__).parent
COUNTRIES = {"한국": "KR", "미국": "US", "일본": "JP", "러시아": "RU"}  # 한국은 비교 기준


def normalize(text):
    return re.sub(r"\s+", " ", text.replace("_", " ")).strip()


keywords = json.loads((BASE / "attribute_keywords.json").read_text(encoding="utf-8"))
KEYWORDS = {a.replace(" ", ""): {normalize(k) for k in v} for a, v in keywords.items()}
MAX_N = max(len(k.split()) for v in KEYWORDS.values() for k in v)
kiwi = Kiwi()
model = joblib.load(BASE / "xgb.pkl")  # 직접 만든 파일만 불러올 것


# --- 아래 형태소 분석 코드는 kiwi_형태소분석.ipynb에서 그대로 옮김 ---
KEEP_TAGS = {'NNG', 'NNP', 'NNB', 'VV', 'VA', 'XR', 'VX'}
NEG_ADVERBS = {'안', '못'}          # MAG 중 부정 부사만 예외로 유지
NEG_AUX = {'않', '못하'}            # VX 중 부정 보조용언(않다/못하다)
PRED_SUFFIX_TAGS = {'XSA', 'XSV'}   # 명사를 용언으로 만드는 접미사 (예: 사용+하다, 실망+하다)


def _base_tag(tag: str) -> str:
    # kiwi는 불규칙 활용 어간에 VV-I / VA-R 처럼 접미사를 붙이므로, '-' 앞부분만 비교
    return tag.split('-')[0]


def _stem_span(raw, i):
    """i번째 토큰에서 시작하는 용언 어간의 (표면형, 다음 인덱스)를 반환. 해당 없으면 None."""
    tok = raw[i]
    base = _base_tag(tok.tag)
    n = len(raw)
    if base in ('VV', 'VA'):
        return tok.form, i + 1
    if base == 'XR':
        j = i + 1
        text = tok.form
        if j < n and raw[j].tag == 'XSA' and raw[j].form == '하':  # 촉촉+하다 등
            text += raw[j].form
            j += 1
        return text, j
    if base in ('NNG', 'NNP'):
        j = i + 1
        if j < n and raw[j].tag in PRED_SUFFIX_TAGS and raw[j].form == '하':  # 사용+하다 등
            return tok.form + raw[j].form, j + 1
    return None


def _match_negation(raw, start):
    """start 위치부터 '지(+조사)? + 않다/못하다' 부정 표현이 이어지는지 확인해
    (이어붙일 문자열, 다음 인덱스)를 반환. 아니면 None."""
    n = len(raw)
    j = start
    if not (j < n and raw[j].tag == 'EC' and raw[j].form == '지'):
        return None
    j += 1
    while j < n and raw[j].tag in ('JX', 'JKO', 'JKB', 'JKS'):  # '촉촉하진(=하지+ㄴ) 않아요' 같은 축약 처리
        j += 1
    if j < n and raw[j].tag == 'VX' and raw[j].form in NEG_AUX:
        return f'지_{raw[j].form}다', j + 1
    if j < n and raw[j].tag == 'MAG' and raw[j].form == '못' and j + 1 < n \
            and raw[j + 1].tag == 'VV' and raw[j + 1].form == '하':
        return '지_못하다', j + 2
    return None


def tokenize(text: str) -> str:
    if not isinstance(text, str) or not text.strip():
        return ''

    raw = list(kiwi.tokenize(text))
    tokens = []
    i, n = 0, len(raw)

    while i < n:
        tok = raw[i]
        base = _base_tag(tok.tag)

        # (1) 용언 어간 + '지 않다/못하다' -> "~하지 않다"를 하나의 토큰으로 결합
        stem = _stem_span(raw, i)
        if stem:
            stem_text, j = stem
            neg = _match_negation(raw, j)
            if neg:
                suffix, next_i = neg
                tokens.append(f'{stem_text}{suffix}')
                i = next_i
                continue

        # (2) 부정 부사(안/못) 바로 뒤에 용언이 오는 경우 -> 하나의 토큰으로 결합
        if tok.tag == 'MAG' and tok.form in NEG_ADVERBS:
            merged = None
            j = i + 1
            if j < n:
                nxt = raw[j]
                nbase = _base_tag(nxt.tag)
                if nbase in ('VV', 'VA'):
                    merged = (f'{tok.form}_{nxt.form}다', j + 1)
                elif nbase == 'XR':
                    k = j + 1
                    extra = ''
                    if k < n and raw[k].tag == 'XSA' and raw[k].form == '하':
                        extra = raw[k].form
                        k += 1
                    merged = (f'{tok.form}_{nxt.form}{extra}다', k)
            if merged:
                tokens.append(merged[0])
                i = merged[1]
                continue
            tokens.append(tok.form)  # 뒤에 용언이 없으면 부정 부사만 유지
            i += 1
            continue

        if base not in KEEP_TAGS:
            i += 1
            continue

        form = tok.form
        if base in ('VV', 'VA', 'VX'):
            form = form + '다'
        tokens.append(form)
        i += 1

    return ' '.join(tokens)


def match(morphs):
    tokens = normalize(morphs).split()
    grams = {" ".join(tokens[i:i + n])
             for n in range(1, MAX_N + 1) for i in range(len(tokens) - n + 1)}
    return {a: int(bool(k & grams)) for a, k in KEYWORDS.items()}


def predict(flags_list):
    cols = list(model.feature_names_in_)
    result = {}
    for name, code in COUNTRIES.items():
        rows = []
        for flags in flags_list:
            for i in range(1, 11):
                row = dict.fromkeys(cols, 0)
                row["제품_ID"] = f"{code}_P{i:02d}"
                for a, v in flags.items():
                    row[a] = v
                    if name != "한국":
                        row[f"국가_{name}_x_{a}"] = v
                rows.append(row)
        x = pd.DataFrame(rows, columns=cols)
        x["제품_ID"] = x["제품_ID"].astype("category")
        result[name] = float(model.predict_proba(x)[:, 1].mean())
    return result


if __name__ == "__main__":
    lines = Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()
    flags = [match(tokenize(s)) for s in lines if s.strip()]
    if not flags:
        sys.exit("리뷰가 없음")
    print("속성 언급률:", {a: round(sum(f[a] for f in flags) / len(flags), 2) for a in KEYWORDS})
    base = predict([dict.fromkeys(KEYWORDS, 0)])
    for name, p in predict(flags).items():
        print(f"{name}: {p:.3f} (속성 미언급 대비 {p - base[name]:+.3f})")

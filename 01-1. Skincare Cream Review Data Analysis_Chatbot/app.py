"""실행: streamlit run app.py
같은 폴더: predict_export.py, attribute_keywords.json, xgb.pkl, 분석 PDF
"""
import os
from pathlib import Path

import pandas as pd
import streamlit as st
from pypdf import PdfReader
from sklearn.feature_extraction.text import TfidfVectorizer

import predict_export as pe

BASE = Path(__file__).parent
SYSTEM = (
    "한국어로만 답함. 존댓말 없이 '~임', '~함'으로 씀. "
    "제공된 [예측 결과]와 [문서]에 있는 내용만 사용함. 숫자를 새로 계산하거나 만들지 않음. "
    "근거가 없으면 모른다고 답함. 문서를 쓰면 쪽 번호를 표시함. "
    "예측은 국가별 만족 반응의 참고 지표이며 수출 성공 예측이 아님을 밝힘."
)


@st.cache_resource
def build_index():
    pages = []
    for pdf in BASE.glob("*.pdf"):
        for no, page in enumerate(PdfReader(pdf).pages, 1):
            text = (page.extract_text() or "").strip()
            if text:
                pages.append((no, text))
    if not pages:
        return None
    vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4))
    return pages, vec, vec.fit_transform([t for _, t in pages])


def search(question, k=4):
    index = build_index()
    if index is None:
        return []
    pages, vec, matrix = index
    scores = (matrix @ vec.transform([question]).T).toarray().ravel()
    return [pages[i] for i in scores.argsort()[::-1][:k] if scores[i] > 0]


def predict_table(reviews):
    flags = [pe.match(pe.tokenize(r)) for r in reviews]
    base = pe.predict([dict.fromkeys(pe.KEYWORDS, 0)])
    table = pd.DataFrame(
        [(c, round(p, 3), round(p - base[c], 3)) for c, p in pe.predict(flags).items()],
        columns=["국가", "평균 확률", "속성 미언급 대비"],
    )
    rates = {a: round(sum(f[a] for f in flags) / len(flags), 3) for a in pe.KEYWORDS}
    return table, rates


def ask_llm(provider, model, prompt):
    if provider == "Claude API":
        import anthropic
        res = anthropic.Anthropic().messages.create(
            model=model, max_tokens=1000, system=SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )
        return "".join(b.text for b in res.content if b.type == "text")
    from ollama import chat
    res = chat(model=model, messages=[
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": prompt},
    ])
    return res.message.content


st.title("한국 크림 리뷰 → 수출 후보국 참고 챗봇")
st.caption("만족 반응 참고 지표임. 판매량·시장 규모·규제는 반영하지 않음. "
           "학습 데이터는 수작업 정제를 거쳤고, 신규 입력에는 적용하지 않음.")

provider = st.sidebar.radio("답변 생성", ["사용 안 함", "Claude API", "로컬(Ollama)"])
model = ""
if provider == "Claude API":
    model = st.sidebar.text_input("모델", "claude-sonnet-5-5")
    if not os.getenv("ANTHROPIC_API_KEY"):
        st.sidebar.warning("환경변수 ANTHROPIC_API_KEY 필요")
elif provider == "로컬(Ollama)":
    model = st.sidebar.text_input("내려받은 모델 이름")

raw = st.text_area("한국어 리뷰 (한 줄에 1건)")
if st.button("예측"):
    reviews = [r for r in raw.splitlines() if r.strip()]
    if reviews:
        st.session_state.result = (*predict_table(reviews), len(reviews))
    else:
        st.warning("리뷰를 입력해야 함")

result_text = "아직 예측하지 않음"
if "result" in st.session_state:
    table, rates, n = st.session_state.result
    st.dataframe(table, hide_index=True)
    st.write(f"리뷰 {n}건의 속성 언급률", rates)
    result_text = f"리뷰 {n}건\n{table.to_string(index=False)}\n속성 언급률: {rates}"

question = st.chat_input("분석 결과나 문서 내용을 질문")
if question:
    st.chat_message("user").write(question)
    docs = search(question)
    with st.chat_message("assistant"):
        if build_index() is None:
            st.warning("폴더에 분석 PDF가 없음")
        if provider != "사용 안 함" and model:
            context = "\n\n".join(f"({no}쪽) {t}" for no, t in docs)
            try:
                st.write(ask_llm(provider, model,
                                 f"[예측 결과]\n{result_text}\n\n[문서]\n{context}\n\n[질문]\n{question}"))
            except Exception as e:
                st.error(f"답변 생성 실패: {e}")
        else:
            st.write("관련 문서 쪽: " + (", ".join(f"{no}쪽" for no, _ in docs) or "없음"))
            for no, t in docs:
                with st.expander(f"{no}쪽"):
                    st.text(t)

import os, re, json
from io import BytesIO
from flask import Flask, request, jsonify, send_from_directory
from werkzeug.utils import secure_filename
from openai import OpenAI

app = Flask(__name__, static_folder=".", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024
ALLOWED = {"txt", "md", "pdf", "docx", "pptx"}
MODEL = os.getenv("AI_MODEL", "llama-3.3-70b-versatile")

def ai_client():
    key = os.getenv("GROQ_API_KEY", "").strip()
    if not key:
        raise RuntimeError("مفتاح Groq غير مضبوط. أضف GROQ_API_KEY في Environment على Render.")
    return OpenAI(api_key=key, base_url="https://api.groq.com/openai/v1")

def extract_text(file):
    name = secure_filename(file.filename or "lecture")
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ALLOWED:
        raise ValueError("نوع الملف غير مدعوم. استخدم TXT أو MD أو PDF أو DOCX أو PPTX.")
    raw = file.read()
    if not raw:
        raise ValueError("الملف فارغ.")
    if ext in {"txt", "md"}:
        return raw.decode("utf-8-sig", errors="replace")
    stream = BytesIO(raw)
    if ext == "pdf":
        import fitz
        doc = fitz.open(stream=stream, filetype="pdf")
        return "\n".join(p.get_text() for p in doc)
    if ext == "docx":
        from docx import Document
        doc = Document(stream)
        return "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    if ext == "pptx":
        from pptx import Presentation
        prs = Presentation(stream)
        return "\n".join(s.text for slide in prs.slides for s in slide.shapes if hasattr(s, "text") and s.text.strip())
    raise ValueError("تعذرت قراءة الملف.")

def ask_json(messages, max_tokens=3000):
    response = ai_client().chat.completions.create(
        model=MODEL, messages=messages, temperature=0.3,
        response_format={"type": "json_object"}, max_tokens=max_tokens
    )
    content = response.choices[0].message.content or "{}"
    return json.loads(content)

@app.get("/")
def home():
    return send_from_directory(".", "index.html")

@app.get("/api/health")
def health():
    return jsonify(ok=True, ai_configured=bool(os.getenv("GROQ_API_KEY", "").strip()), provider="Groq",
                   model=MODEL if os.getenv("GROQ_API_KEY", "").strip() else None)

@app.post("/api/study")
def study():
    try:
        text = (request.form.get("text") or "").strip()
        uploaded = request.files.get("file")
        if uploaded and uploaded.filename:
            extracted = extract_text(uploaded).strip()
            text = (text + "\n\n" + extracted).strip() if text else extracted
        if len(text) < 40:
            return jsonify(ok=False, error="أدخل محاضرة لا تقل عن 40 حرفًا أو ملفًا يحتوي على نص."), 400
        text = text[:40000]
        data = ask_json([
            {"role":"system","content":"""أنت أستاذ يساعد الطالب على الفهم والحفظ. اعتمد فقط على المحاضرة ولا تخترع معلومات. أعد JSON فقط بالمفاتيح: summary (ملخص عربي واضح ومنظم)، question (كائن فيه question سؤال واحد، options أربعة اقتراحات قصيرة، answer الإجابة الصحيحة). اجعل السؤال الأول أساسيًا ومناسبًا لمحتوى الدرس."""},
            {"role":"user","content":text}
        ], 4500)
        q = data.get("question") or {}
        if not q.get("question"):
            raise ValueError("لم يتم إنشاء سؤال. أعد المحاولة.")
        return jsonify(ok=True, lesson=text, summary=data.get("summary",""), question=q)
    except ValueError as e:
        return jsonify(ok=False,error=str(e)),400
    except Exception as e:
        app.logger.exception("study failed")
        return jsonify(ok=False,error=clean_error(e)),500

@app.post("/api/answer")
def answer():
    try:
        body=request.get_json(force=True)
        lesson=(body.get("lesson") or "")[:40000]
        question=body.get("question") or ""
        answer_text=body.get("answer") or ""
        history=body.get("history") or []
        if not lesson or not question or not answer_text:
            return jsonify(ok=False,error="بيانات الإجابة غير مكتملة."),400
        history_text=json.dumps(history[-8:],ensure_ascii=False)
        data=ask_json([
            {"role":"system","content":"""أنت مدرب حفظ ذكي. قيّم إجابة الطالب بالاعتماد على الدرس فقط، وكن منصفًا: اقبل الصياغة المختلفة إذا كان المعنى صحيحًا. أعد JSON فقط بهذه المفاتيح: correct (true/false)، feedback (تعليق عربي موجز يوضح الصواب أو ما ينقص)، tip (اقتراح قصير للحفظ)، next_question (كائن به question وoptions من أربعة اقتراحات وanswer). أنشئ سؤالًا جديدًا مختلفًا عن الأسئلة السابقة، وغيّر نوعه أو زاويته تدريجيًا. لا تكشف الإجابة الصحيحة ضمن الخيارات بطريقة مميزة."""},
            {"role":"user","content":"المحاضرة:\n"+lesson+"\n\nالأسئلة السابقة وإجابات الطالب:\n"+history_text+"\n\nالسؤال الحالي: "+question+"\nإجابة الطالب: "+answer_text+"\nقيّم الإجابة ثم أنشئ السؤال التالي."}
        ], 1800)
        nxt=data.get("next_question") or {}
        if not nxt.get("question"):
            raise ValueError("تعذر إنشاء السؤال التالي.")
        return jsonify(ok=True,correct=bool(data.get("correct")),feedback=data.get("feedback",""),tip=data.get("tip",""),next_question=nxt)
    except Exception as e:
        app.logger.exception("answer failed")
        return jsonify(ok=False,error=clean_error(e)),500

def clean_error(e):
    msg=str(e)
    low=msg.lower()
    if "401" in msg or "authentication" in low or "api key" in low:
        return "فشل التحقق من مفتاح Groq. راجع GROQ_API_KEY في Render دون مشاركة المفتاح."
    if "model" in low and ("not found" in low or "decommission" in low):
        return "النموذج غير متاح. غيّر AI_MODEL في Render إلى نموذج Groq متاح."
    if "429" in msg or "rate limit" in low:
        return "تم تجاوز حد الطلبات مؤقتًا. انتظر قليلًا ثم أعد المحاولة."
    return "حدث خطأ أثناء الاتصال بالذكاء الاصطناعي. راجع Render Logs."

@app.errorhandler(413)
def too_large(_):
    return jsonify(ok=False,error="حجم الملف يتجاوز 12 ميغابايت."),413

if __name__ == "__main__":
    app.run(host="0.0.0.0",port=int(os.getenv("PORT","5000")))

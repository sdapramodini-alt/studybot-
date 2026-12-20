from flask import (
    Flask,
    render_template,
    request,
    jsonify,
    session,
    redirect,
    url_for
)

import json
import re
import os
import time
import sqlite3
import uuid
import base64
import threading
from datetime import datetime, timedelta
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak, KeepTogether

from concurrent.futures import ThreadPoolExecutor

import requests
from dotenv import load_dotenv
from google import genai
from google.genai import types
from werkzeug.security import generate_password_hash, check_password_hash


app = Flask(__name__)

# ==================================================
# SECRET KEY
# ==================================================

app.secret_key = "studybot-secret-key"


# ==================================================
# STUDYBOT ACCOUNTS AND PROFILES
# ==================================================

DATABASE = "studybot.db"


def get_db_connection():
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database():

    connection = get_db_connection()

    # --------------------------------------------------
    # MAIN ACCOUNTS
    # --------------------------------------------------

    connection.execute("""
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_name TEXT UNIQUE NOT NULL,
            password_hash TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # --------------------------------------------------
    # MIGRATE OLD ACCOUNTS TABLE
    #
    # If an older studybot.db already exists and the
    # accounts table does not have password_hash,
    # add the missing column.
    # --------------------------------------------------

    account_columns = connection.execute(
        "PRAGMA table_info(accounts)"
    ).fetchall()

    column_names = [
        column["name"]
        for column in account_columns
    ]

    if "password_hash" not in column_names:
        connection.execute("""
            ALTER TABLE accounts
            ADD COLUMN password_hash TEXT
        """)

    # --------------------------------------------------
    # USER PROFILES
    #
    # One main account can have many profiles.
    #
    # Profiles are created ONLY when the account owner
    # chooses to create them.
    # --------------------------------------------------

    connection.execute("""
        CREATE TABLE IF NOT EXISTS profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,

            account_id INTEGER NOT NULL,

            display_name TEXT,

            username TEXT NOT NULL,

            password_hash TEXT NOT NULL,

            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

            FOREIGN KEY (account_id)
                REFERENCES accounts(id),

            UNIQUE(account_id, username)
        )
    """)

    # --------------------------------------------------
    # MIGRATE OLD PROFILES TABLE
    #
    # Older versions may not have display_name.
    # --------------------------------------------------

    profile_columns = connection.execute(
        "PRAGMA table_info(profiles)"
    ).fetchall()

    profile_column_names = [
        column["name"]
        for column in profile_columns
    ]

    if "display_name" not in profile_column_names:
        connection.execute("""
            ALTER TABLE profiles
            ADD COLUMN display_name TEXT
        """)

    # --------------------------------------------------
    # OLD STUDENTS TABLE
    #
    # Kept temporarily so old databases do not break.
    #
    # We DO NOT automatically create users anymore.
    # --------------------------------------------------

    connection.execute("""
        CREATE TABLE IF NOT EXISTS students (
            id INTEGER PRIMARY KEY AUTOINCREMENT,

            username TEXT UNIQUE NOT NULL,

            password_hash TEXT NOT NULL,

            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # --------------------------------------------------
    # PROFILE-SCOPED CHAT MESSAGES
    #
    # Every child's conversations are tied to BOTH the
    # main account and the selected profile. This keeps
    # one child's study data separate from another child's.
    # --------------------------------------------------

    connection.execute("""
        CREATE TABLE IF NOT EXISTS chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            profile_id INTEGER NOT NULL,
            chat_id TEXT NOT NULL,
            role TEXT NOT NULL,
            message TEXT NOT NULL,
            emotion TEXT,
            job_id TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (account_id) REFERENCES accounts(id),
            FOREIGN KEY (profile_id) REFERENCES profiles(id)
        )
    """)

    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_chat_messages_profile
        ON chat_messages(profile_id, created_at)
    """)

    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_chat_messages_chat
        ON chat_messages(profile_id, chat_id, created_at)
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS generated_papers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            profile_id INTEGER NOT NULL,
            topic TEXT NOT NULL,
            level TEXT NOT NULL,
            difficulty TEXT NOT NULL,
            question_type TEXT NOT NULL,
            question_count INTEGER NOT NULL,
            questions_json TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (account_id) REFERENCES accounts(id),
            FOREIGN KEY (profile_id) REFERENCES profiles(id)
        )
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_generated_papers_profile
        ON generated_papers(account_id, profile_id, created_at)
    """)

    # Profile-specific student learning questionnaire and AI analysis.
    # This is additive and does not alter existing account/profile tables.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS student_learning_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            profile_id INTEGER NOT NULL UNIQUE,
            questionnaire_json TEXT NOT NULL,
            report_json TEXT NOT NULL,
            setup_complete INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (account_id) REFERENCES accounts(id),
            FOREIGN KEY (profile_id) REFERENCES profiles(id)
        )
    """)

    connection.commit()
    connection.close()


initialize_database()


# ==================================================
# LOAD ENVIRONMENT VARIABLES
# ==================================================

load_dotenv()

GEMINI_API_KEY = os.getenv(
    "GEMINI_API_KEY"
)

OPENROUTER_API_KEY = os.getenv(
    "OPENROUTER_API_KEY"
)


# ==================================================
# GEMINI CLIENT
# ==================================================

gemini_client = None

if GEMINI_API_KEY:

    gemini_client = genai.Client(
        api_key=GEMINI_API_KEY
    )


# ==================================================
# MODELS
# ==================================================

GEMINI_MODEL = "gemini-3.8-flash"

OPENROUTER_MODEL = "openrouter/free"


# ==================================================
# BACKGROUND AI JOBS
# ==================================================

executor = ThreadPoolExecutor(
    max_workers=3
)

ai_jobs = {}


# ==================================================
# STUDYBOT SYSTEM PROMPT
# ==================================================

SYSTEM_PROMPT = """
You are StudyBot, a friendly AI educational assistant.

Your job is to help students understand subjects clearly,
especially mathematics, engineering, science, and technology.

Always:

- Explain things step by step when appropriate.
- Use simple language.
- Be supportive when the student is confused or struggling.
- Do not give unnecessarily complicated explanations.
- Help the student learn rather than simply giving an answer.

You are having an ongoing conversation with the student.

IMPORTANT:

- Use the conversation history to understand references to previous questions.
- If the student says things like "the previous problem",
  "that question", "continue", "I don't understand that",
  or similar phrases, use the conversation history to determine
  what they are referring to.
- Do not ask the student to repeat information that is already
  available in the conversation history.
- Treat the current student message as the newest message.
- Answer only the CURRENT student message.
- Do not repeat earlier answers unless the student asks you to repeat
  or summarize them.
- Use conversation history only as context and keep the response focused
  on the current question.

You must also detect the emotional state of the CURRENT student's message.

Choose EXACTLY ONE of these emotions:

happy
anxious
confused
frustrated
sad
tired
neutral

Return ONLY valid JSON in this exact format:

{
    "reply": "Your normal StudyBot response here",
    "emotion": "one emotion from the list"
}

Do not add Markdown outside the JSON.
Do not add explanations about the emotion.
"""


# ==================================================
# QUIZ SYSTEM PROMPT
# ==================================================

QUIZ_SYSTEM_PROMPT = """
You are StudyBot's AI Quiz Generator.

Your job is to create educational multiple-choice
questions based on the student's chosen topic and
difficulty level.

Difficulty levels:

Basic:

- Fundamental concepts
- Simple definitions
- Direct calculations
- 1 mark per question

Intermediate:

- Requires understanding and application
- Moderate calculations
- May require more than one step
- 2 marks per question

Hard I:

- Challenging application questions
- Multiple reasoning steps
- 3 marks per question

Hard II:

- Advanced problem solving
- More complex calculations and reasoning
- 4 marks per question

Hard III:

- Expert-level questions
- Complex multi-step reasoning
- 5 marks per question

IMPORTANT:

- Stay strictly within the requested topic.
- Make questions appropriate for the selected difficulty.
- Every question must have exactly 4 options.
- Only ONE option must be correct.
- The answer must be represented by its option index:
  0, 1, 2, or 3.
- Provide a short explanation for the correct answer.
- Do not make obviously incorrect joke options.
- Avoid ambiguous questions.
- Do not repeat the same question.

Return ONLY valid JSON.

Use exactly this structure:

{
    "questions": [
        {
            "question": "Question text",
            "options": [
                "Option A",
                "Option B",
                "Option C",
                "Option D"
            ],
            "answer": 0,
            "explanation": "Short explanation of the correct answer."
        }
    ]
}
"""


# ==================================================
# ERROR DETECTION
# ==================================================

def is_quota_error(error):

    text = str(error).lower()

    quota_words = [
        "quota",
        "resource_exhausted",
        "rate limit",
        "rate_limit",
        "too many requests",
        "429"
    ]

    return any(
        word in text
        for word in quota_words
    )


def is_temporary_error(error):

    text = str(error).lower()

    temporary_words = [
        "500",
        "502",
        "503",
        "504",
        "internal server error",
        "service unavailable",
        "temporarily unavailable",
        "timeout"
    ]

    return any(
        word in text
        for word in temporary_words
    )


# ==================================================
# PARSE AI CHAT RESPONSE
# ==================================================

def parse_ai_response(response_text):

    try:

        cleaned = response_text.strip()

        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]

        elif cleaned.startswith("```"):
            cleaned = cleaned[3:]

        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]

        cleaned = cleaned.strip()

        data = json.loads(cleaned)

        reply = data.get(
            "reply",
            ""
        ).strip()

        emotion = data.get(
            "emotion",
            "neutral"
        ).strip().lower()

        allowed_emotions = [
            "happy",
            "anxious",
            "confused",
            "frustrated",
            "sad",
            "tired",
            "neutral"
        ]

        if emotion not in allowed_emotions:
            emotion = "neutral"

        if not reply:

            reply = (
                "I'm here to help. "
                "What would you like to study?"
            )

        return reply, emotion

    except Exception:

        return (
            response_text.strip(),
            "neutral"
        )


# ==================================================
# PARSE QUIZ RESPONSE
# ==================================================

def parse_quiz_response(response_text):
    if response_text is None:
        raise ValueError("The AI provider returned an empty response.")
    if not isinstance(response_text, str):
        response_text = str(response_text)
    original = response_text
    cleaned = response_text.strip()
    if not cleaned:
        raise ValueError("The AI provider returned empty text instead of quiz JSON.")

    cleaned = re.sub(r"^\s*```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```\s*$", "", cleaned)
    if not cleaned.startswith("{"):
        first_brace = cleaned.find("{")
        if first_brace >= 0:
            cleaned = cleaned[first_brace:]
    if not cleaned.endswith("}"):
        last_brace = cleaned.rfind("}")
        if last_brace >= 0:
            cleaned = cleaned[:last_brace + 1]
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as error:
        preview = original[:350].replace("\n", " ")
        raise ValueError(
            f"AI response was not valid JSON ({error}). Response preview: {preview!r}"
        ) from error

    if not isinstance(data, dict):
        raise ValueError("Quiz JSON must be an object containing a 'questions' list.")
    questions = data.get("questions", [])
    if not isinstance(questions, list):
        raise ValueError("Quiz JSON field 'questions' must be a list.")

    cleaned_questions = []
    for question in questions:
        if not isinstance(question, dict):
            continue
        question_text = question.get("question", "")
        if not isinstance(question_text, str):
            question_text = str(question_text or "")
        question_text = question_text.strip()
        options = question.get("options", [])
        answer = question.get("answer")
        explanation = question.get("explanation", "")
        if not isinstance(explanation, str):
            explanation = str(explanation or "")
        explanation = explanation.strip()

        if not question_text or not isinstance(options, list) or len(options) != 4:
            continue
        if not all(isinstance(option, (str, int, float)) for option in options):
            continue
        options = [str(option).strip() for option in options]
        if not all(options):
            continue
        if isinstance(answer, str):
            letter = answer.strip().upper()
            if letter in ("A", "B", "C", "D"):
                answer = ord(letter) - ord("A")
            elif letter.isdigit():
                answer = int(letter)
        if isinstance(answer, bool) or not isinstance(answer, int) or answer not in (0, 1, 2, 3):
            continue
        cleaned_questions.append({
            "question": question_text,
            "options": options,
            "answer": answer,
            "explanation": explanation
        })

    if not cleaned_questions:
        raise ValueError(
            "The AI response contained no valid quiz questions. "
            "Each question needs four options and an answer index from 0 to 3."
        )
    return cleaned_questions



def prepare_history(history):

    if not isinstance(
        history,
        list
    ):
        return []

    cleaned_history = []

    for item in history[-12:]:

        if not isinstance(
            item,
            dict
        ):
            continue

        role = item.get(
            "role"
        )

        text = item.get(
            "text"
        )

        if role not in [
            "user",
            "bot"
        ]:
            continue

        if not isinstance(
            text,
            str
        ):
            continue

        text = text.strip()

        if not text:
            continue

        cleaned_history.append({

            "role":
                role,

            "text":
                text

        })

    return cleaned_history


# ==================================================
# BUILD GEMINI CHAT PROMPT
# ==================================================

def build_gemini_prompt(
    message,
    history
):

    conversation_text = ""

    if history:

        conversation_text = (
            "\n\nCONVERSATION HISTORY:\n"
        )

        for item in history:

            if item["role"] == "user":

                conversation_text += (
                    "Student: "
                    + item["text"]
                    + "\n"
                )

            else:

                conversation_text += (
                    "StudyBot: "
                    + item["text"]
                    + "\n"
                )

    prompt = (

        SYSTEM_PROMPT

        + conversation_text

        + "\n\nCURRENT STUDENT MESSAGE:\n"

        + message

    )

    return prompt


# ==================================================
# ASK GEMINI - CHAT
# ==================================================

def ask_gemini(
    message,
    history
):

    if not gemini_client:

        raise Exception(
            "Gemini API key not configured."
        )

    max_attempts = 3

    for attempt in range(
        max_attempts
    ):

        try:

            prompt = build_gemini_prompt(
                message,
                history
            )

            response = (
                gemini_client
                .models
                .generate_content(
                    model=GEMINI_MODEL,
                    contents=prompt
                )
            )

            print(
                "Gemini succeeded."
            )

            return parse_ai_response(
                response.text
            )

        except Exception as error:

            print(
                "Gemini error:",
                error
            )

            if is_quota_error(error):

                print(
                    "Gemini quota exceeded. "
                    "Switching to OpenRouter."
                )

                raise error

            if (
                is_temporary_error(error)
                and attempt < max_attempts - 1
            ):

                wait_time = 2 ** attempt

                print(
                    f"Temporary Gemini error. "
                    f"Retrying in "
                    f"{wait_time} seconds..."
                )

                time.sleep(
                    wait_time
                )

                continue

            raise error


# ==================================================
# ASK OPENROUTER - CHAT
# ==================================================

def ask_openrouter(
    message,
    history
):

    if not OPENROUTER_API_KEY:

        raise Exception(
            "OpenRouter API key not configured."
        )

    url = (
        "https://openrouter.ai/api/v1/chat/completions"
    )

    headers = {

        "Authorization":
            f"Bearer {OPENROUTER_API_KEY}",

        "Content-Type":
            "application/json"

    }

    messages = [

        {
            "role":
                "system",

            "content":
                SYSTEM_PROMPT

        }

    ]

    for item in history:

        if item["role"] == "user":

            messages.append({

                "role":
                    "user",

                "content":
                    item["text"]

            })

        elif item["role"] == "bot":

            messages.append({

                "role":
                    "assistant",

                "content":
                    item["text"]

            })

    messages.append({

        "role":
            "user",

        "content":
            message

    })

    data = {

        "model":
            OPENROUTER_MODEL,

        "messages":
            messages

    }

    response = requests.post(

        url,

        headers=headers,

        json=data,

        timeout=60

    )

    response.raise_for_status()

    result = response.json()

    ai_text = (
        result["choices"][0]
        ["message"]
        ["content"]
    )

    print(
        "OpenRouter succeeded."
    )

    return parse_ai_response(
        ai_text
    )


# ==================================================
# GENERATE AI CHAT REPLY
# ==================================================

def generate_reply(
    message,
    history
):

    try:

        reply, emotion = ask_gemini(
            message,
            history
        )

        print(
            "Detected emotion:",
            emotion
        )

        return (
            reply,
            emotion,
            "Gemini"
        )

    except Exception as gemini_error:

        print(
            "Gemini failed:",
            gemini_error
        )

        try:

            reply, emotion = ask_openrouter(
                message,
                history
            )

            print(
                "Detected emotion:",
                emotion
            )

            return (
                reply,
                emotion,
                "OpenRouter"
            )

        except Exception as openrouter_error:

            print(
                "OpenRouter failed:",
                openrouter_error
            )

            return (

                "I'm having trouble connecting "
                "to the AI right now. "
                "Please try again in a moment.",

                "neutral",

                "None"

            )


# ==================================================
# BUILD QUIZ PROMPT
# ==================================================

def build_quiz_prompt(
    topic,
    question_count,
    difficulty
):

    difficulty_marks = {

        "Basic": 1,

        "Intermediate": 2,

        "Hard I": 3,

        "Hard II": 4,

        "Hard III": 5

    }

    marks = difficulty_marks.get(
        difficulty,
        1
    )

    prompt = f"""

{QUIZ_SYSTEM_PROMPT}

Generate exactly {question_count} multiple-choice
questions about:

TOPIC:
{topic}

DIFFICULTY:
{difficulty}

MARKS PER QUESTION:
{marks}

Return ONLY the JSON object.
Do not include Markdown code fences.
"""

    return prompt


# ==================================================
# ASK GEMINI - QUIZ
# ==================================================

def ask_gemini_quiz(
    topic,
    question_count,
    difficulty
):

    if not gemini_client:

        raise Exception(
            "Gemini API key not configured."
        )

    max_attempts = 3

    for attempt in range(
        max_attempts
    ):

        try:

            prompt = build_quiz_prompt(
                topic,
                question_count,
                difficulty
            )

            response = (
                gemini_client
                .models
                .generate_content(
                    model=GEMINI_MODEL,
                    contents=prompt
                )
            )

            print(
                "Gemini quiz generation succeeded."
            )

            return parse_quiz_response(
                response.text
            )

        except Exception as error:

            print(
                "Gemini quiz error:",
                error
            )

            if is_quota_error(error):

                print(
                    "Gemini quota exceeded. "
                    "Switching to OpenRouter for quiz."
                )

                raise error

            if (
                is_temporary_error(error)
                and attempt < max_attempts - 1
            ):

                wait_time = 2 ** attempt

                print(
                    f"Temporary Gemini quiz error. "
                    f"Retrying in {wait_time} seconds..."
                )

                time.sleep(
                    wait_time
                )

                continue

            raise error


# ==================================================
# ASK OPENROUTER - QUIZ
# ==================================================

def ask_openrouter_quiz(topic, question_count, difficulty):
    if not OPENROUTER_API_KEY:
        raise Exception("OpenRouter API key not configured.")

    url = "https://openrouter.ai/api/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json"
    }
    prompt = build_quiz_prompt(topic, question_count, difficulty)
    data = {
        "model": OPENROUTER_MODEL,
        "messages": [
            {"role": "system", "content": QUIZ_SYSTEM_PROMPT},
            {"role": "user", "content": prompt}
        ]
    }

    response = requests.post(url, headers=headers, json=data, timeout=60)
    if not response.ok:
        try:
            detail = response.json()
        except ValueError:
            detail = response.text[:500]
        raise RuntimeError(
            f"OpenRouter HTTP {response.status_code}: {str(detail)[:700]}"
        )

    try:
        result = response.json()
    except ValueError as error:
        raise RuntimeError(
            f"OpenRouter returned non-JSON API data: {response.text[:350]!r}"
        ) from error

    choices = result.get("choices") or []
    if not choices:
        raise RuntimeError(
            f"OpenRouter response had no choices: {str(result)[:700]}"
        )

    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, list):
        ai_text = "\n".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part)
            for part in content
            if (isinstance(part, dict) and part.get("text")) or isinstance(part, str)
        ).strip()
    elif isinstance(content, str):
        ai_text = content.strip()
    else:
        ai_text = ""

    if not ai_text:
        raise RuntimeError(
            "OpenRouter returned no quiz text. "
            f"finish_reason={choices[0].get('finish_reason')!r}, "
            f"refusal={message.get('refusal')!r}, response={str(result)[:700]}"
        )

    print("OpenRouter returned quiz text; validating JSON format.")
    return parse_quiz_response(ai_text)



def generate_quiz(
    topic,
    question_count,
    difficulty
):

    try:

        questions = ask_gemini_quiz(
            topic,
            question_count,
            difficulty
        )

        return (
            questions,
            "Gemini"
        )

    except Exception as gemini_error:

        print(
            "Gemini quiz failed:",
            gemini_error
        )

        try:

            questions = ask_openrouter_quiz(
                topic,
                question_count,
                difficulty
            )

            return (
                questions,
                "OpenRouter"
            )

        except Exception as openrouter_error:

            print(
                "OpenRouter quiz failed:",
                openrouter_error
            )

            raise Exception(
                "Both AI quiz providers failed."
            )


# ==================================================
# BACKGROUND AI JOB
# ==================================================

def run_ai_job(
    job_id,
    message,
    history,
    account_id,
    profile_id,
    chat_id
):

    try:

        print(
            f"Starting AI job: {job_id}"
        )

        reply, emotion, provider = (
            generate_reply(
                message,
                history
            )
        )

        connection = get_db_connection()

        connection.execute(
            """
            UPDATE chat_messages
            SET emotion = ?
            WHERE account_id = ?
            AND profile_id = ?
            AND job_id = ?
            AND role = ?
            """,
            (
                emotion,
                account_id,
                profile_id,
                job_id,
                "user"
            )
        )

        connection.execute(
            """
            INSERT INTO chat_messages (
                account_id,
                profile_id,
                chat_id,
                role,
                message,
                emotion,
                job_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                profile_id,
                chat_id,
                "bot",
                reply,
                emotion,
                job_id
            )
        )

        connection.commit()
        connection.close()

        ai_jobs[job_id] = {

            "status":
                "completed",

            "reply":
                reply,

            "emotion":
                emotion,

            "provider":
                provider,

            "account_id":
                account_id,

            "profile_id":
                profile_id,

            "chat_id":
                chat_id

        }

        print(
            f"AI job completed: {job_id}"
        )

    except Exception as error:

        print(
            f"AI job failed: {job_id}",
            error
        )

        ai_jobs[job_id] = {

            "status":
                "failed",

            "reply":
                (
                    "Sorry, something went wrong "
                    "while processing your question."
                ),

            "emotion":
                "neutral",

            "provider":
                "None",

            "account_id":
                account_id,

            "profile_id":
                profile_id,

            "chat_id":
                chat_id

        }

# ==================================================
# MAIN ACCOUNT LOGIN
# ==================================================

@app.route(
    "/login",
    methods=["GET", "POST"]
)
def login():

    if request.method == "POST":

        account_name = (
            request.form.get(
                "username"
            ) or ""
        ).strip()

        password = (
            request.form.get(
                "password"
            ) or ""
        )

        connection = get_db_connection()

        account = connection.execute(
            """
            SELECT *
            FROM accounts
            WHERE account_name = ?
            """,
            (account_name,)
        ).fetchone()

        connection.close()

        if (
            account is not None
            and account["password_hash"]
            and check_password_hash(
                account["password_hash"],
                password
            )
        ):

            # --------------------------------------------------
            # MAIN ACCOUNT IS AUTHENTICATED
            # --------------------------------------------------

            session.clear()

            session["account_id"] = account["id"]

            session["account_name"] = (
                account["account_name"]
            )

            # --------------------------------------------------
            # CHECK WHETHER THIS ACCOUNT HAS PROFILES
            # --------------------------------------------------

            connection = get_db_connection()

            profile_count = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM profiles
                WHERE account_id = ?
                """,
                (account["id"],)
            ).fetchone()["count"]

            connection.close()

            # --------------------------------------------------
            # NO PROFILES YET
            # --------------------------------------------------

            if profile_count == 0:

                return redirect(
                    url_for(
                        "profile_choice"
                    )
                )

            # --------------------------------------------------
            # PROFILES ALREADY EXIST
            # --------------------------------------------------

            return redirect(
                url_for(
                    "profile_selection"
                )
            )

        return render_template(
            "login.html",
            error=(
                "Incorrect account name "
                "or password."
            )
        )

    return render_template(
        "login.html"
    )


# ==================================================
# REGISTER MAIN ACCOUNT
# ==================================================

@app.route(
    "/register",
    methods=["GET", "POST"]
)
def register():

    if request.method == "POST":

        account_name = (
            request.form.get(
                "username"
            ) or ""
        ).strip()

        password = (
            request.form.get(
                "password"
            ) or ""
        )

        confirm_password = (
            request.form.get(
                "confirm_password"
            ) or ""
        )

        # --------------------------------------------------
        # VALIDATE ACCOUNT NAME
        # --------------------------------------------------

        if not account_name:

            return render_template(
                "register.html",
                error=(
                    "Please enter an account name."
                )
            )

        # --------------------------------------------------
        # VALIDATE PASSWORD
        # --------------------------------------------------

        if not password:

            return render_template(
                "register.html",
                error=(
                    "Please enter a password."
                )
            )

        if password != confirm_password:

            return render_template(
                "register.html",
                error=(
                    "The passwords do not match."
                )
            )

        connection = get_db_connection()

        # --------------------------------------------------
        # CHECK MAIN ACCOUNT
        # --------------------------------------------------

        existing = connection.execute(
            """
            SELECT id
            FROM accounts
            WHERE account_name = ?
            """,
            (account_name,)
        ).fetchone()

        if existing is not None:

            connection.close()

            return render_template(
                "register.html",
                error=(
                    "That account name already exists. "
                    "Please choose another one."
                )
            )

        # --------------------------------------------------
        # CREATE MAIN ACCOUNT
        #
        # NO PROFILE IS CREATED HERE.
        # --------------------------------------------------

        connection.execute(
            """
            INSERT INTO accounts (
                account_name,
                password_hash
            )
            VALUES (?, ?)
            """,
            (
                account_name,
                generate_password_hash(password)
            )
        )

        connection.commit()
        connection.close()

        print(
            "New StudyBot main account created:",
            account_name
        )

        return redirect(
            url_for("login")
        )

    return render_template(
        "register.html"
    )


# ==================================================
# PROFILE CHOICE
# ==================================================

@app.route(
    "/profile-choice",
    methods=["GET", "POST"]
)
def profile_choice():

    # --------------------------------------------------
    # MAIN ACCOUNT MUST BE LOGGED IN
    # --------------------------------------------------

    if "account_id" not in session:

        return redirect(
            url_for("login")
        )

    # --------------------------------------------------
    # HANDLE USER CHOICE
    # --------------------------------------------------

    if request.method == "POST":

        choice = (
            request.form.get(
                "choice"
            ) or ""
        ).strip().lower()

        # --------------------------------------------------
        # YES
        # --------------------------------------------------

        if choice == "yes":

            session.pop(
                "account_only",
                None
            )

            return redirect(
                url_for("create_profile")
            )

        # --------------------------------------------------
        # NO
        # --------------------------------------------------

        if choice == "no":

            session.pop(
                "profile_id",
                None
            )

            session.pop(
                "username",
                None
            )

            session["account_only"] = True

            return redirect(
                url_for("home")
            )

    return render_template(
        "profile-choice.html",
        account_name=session.get(
            "account_name",
            ""
        )
    )


# ==================================================
# PROFILE SELECTION
# ==================================================

@app.route(
    "/profile-selection"
)
def profile_selection():

    if "account_id" not in session:

        return redirect(
            url_for("login")
        )

    connection = get_db_connection()

    profiles = connection.execute(
        """
        SELECT id, username, display_name
        FROM profiles
        WHERE account_id = ?
        ORDER BY id
        """,
        (
            session["account_id"],
        )
    ).fetchall()

    connection.close()

    # --------------------------------------------------
    # If somehow there are no profiles, return to
    # profile-choice rather than showing an empty list.
    # --------------------------------------------------

    if not profiles:

        return redirect(
            url_for("profile_choice")
        )

    return render_template(
        "profile-selection.html",
        profiles=profiles,
        account_name=session.get(
            "account_name",
            ""
        )
    )


# ==================================================
# CREATE PROFILE
# ==================================================

# ==================================================
# CREATE PROFILE
# ==================================================

@app.route(
    "/create-profile",
    methods=["GET", "POST"]
)
def create_profile():

    # --------------------------------------------------
    # MAIN ACCOUNT MUST BE LOGGED IN
    # --------------------------------------------------

    if "account_id" not in session:

        return redirect(
            url_for("login")
        )

    if request.method == "POST":

        display_name = (
            request.form.get(
                "display_name"
            ) or ""
        ).strip()

        username = (
            request.form.get(
                "username"
            ) or ""
        ).strip()

        password = (
            request.form.get(
                "password"
            ) or ""
        )

        confirm_password = (
            request.form.get(
                "confirm_password"
            ) or ""
        )

        # --------------------------------------------------
        # DISPLAY NAME
        # --------------------------------------------------

        if not display_name:

            display_name = username

        # --------------------------------------------------
        # VALIDATE USERNAME
        # --------------------------------------------------

        if not username:

            return render_template(
                "create-profile.html",
                error=(
                    "Please enter a username."
                )
            )

        # --------------------------------------------------
        # VALIDATE PASSWORD
        # --------------------------------------------------

        if not password:

            return render_template(
                "create-profile.html",
                error=(
                    "Please enter a password."
                )
            )

        if password != confirm_password:

            return render_template(
                "create-profile.html",
                error=(
                    "The passwords do not match."
                )
            )

        connection = get_db_connection()

        # --------------------------------------------------
        # CHECK WHETHER USERNAME ALREADY EXISTS
        # UNDER THIS MAIN ACCOUNT
        # --------------------------------------------------

        existing = connection.execute(
            """
            SELECT id
            FROM profiles
            WHERE account_id = ?
            AND username = ?
            """,
            (
                session["account_id"],
                username
            )
        ).fetchone()

        if existing is not None:

            connection.close()

            return render_template(
                "create-profile.html",
                error=(
                    "That username already exists "
                    "under this account."
                )
            )

        # --------------------------------------------------
        # CREATE PROFILE
        # --------------------------------------------------

        profile_cursor = connection.execute(
            """
            INSERT INTO profiles (
                account_id,
                display_name,
                username,
                password_hash
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                session["account_id"],
                display_name,
                username,
                generate_password_hash(password)
            )
        )
        created_profile_id = profile_cursor.lastrowid

        connection.commit()
        connection.close()

        # --------------------------------------------------
        # DISABLE ACCOUNT-ONLY MODE
        # --------------------------------------------------

        session.pop(
            "account_only",
            None
        )

        print(
            "New profile created:",
            username
        )

        # --------------------------------------------------
        # SHOW SUCCESS MESSAGE
        #
        # Instead of immediately sending the user to
        # profile selection, let them decide whether
        # they want to create another profile.
        # --------------------------------------------------

        return render_template(
            "create-profile.html",
            success=True,
            created_username=username,
            created_profile_id=created_profile_id
        )

    # --------------------------------------------------
    # NORMAL CREATE PROFILE PAGE
    # --------------------------------------------------

    return render_template(
        "create-profile.html"
    )

# ==================================================
# PERSONAL STUDY SETUP AND AI LEARNING REPORT
# ==================================================

@app.route("/study-setup/<int:profile_id>", methods=["GET"])
def study_setup(profile_id):
    """Optional first-time study setup for a profile owned by the signed-in account."""
    if "account_id" not in session:
        return redirect(url_for("login"))

    connection = get_db_connection()
    profile = connection.execute(
        "SELECT id, username, display_name FROM profiles WHERE id = ? AND account_id = ?",
        (profile_id, session["account_id"]),
    ).fetchone()
    connection.close()
    if profile is None:
        return redirect(url_for("profile_selection"))

    # The account owner has just selected this profile's optional setup action.
    # The profile is scoped to this account before any profile data is accessed.
    session["profile_id"] = profile["id"]
    session["username"] = profile["username"]
    session["display_name"] = profile["display_name"] or profile["username"]
    session.pop("account_only", None)

    connection = get_db_connection()
    saved = connection.execute(
        "SELECT questionnaire_json, report_json, updated_at FROM student_learning_profiles WHERE account_id = ? AND profile_id = ?",
        (session["account_id"], profile_id),
    ).fetchone()
    connection.close()
    saved_questionnaire = json.loads(saved["questionnaire_json"]) if saved else None
    saved_report = json.loads(saved["report_json"]) if saved else None
    return render_template(
        "study_setup.html",
        profile=profile,
        saved_questionnaire=saved_questionnaire,
        saved_report=saved_report,
        updated_at=saved["updated_at"] if saved else None,
    )


@app.route("/api/study-analysis", methods=["GET", "POST"])
def study_analysis_api():
    if "account_id" not in session or "profile_id" not in session:
        return jsonify({"error": "Please select a study profile first."}), 401

    account_id, profile_id = session["account_id"], session["profile_id"]
    if request.method == "GET":
        connection = get_db_connection()
        row = connection.execute(
            "SELECT questionnaire_json, report_json, updated_at FROM student_learning_profiles WHERE account_id = ? AND profile_id = ?",
            (account_id, profile_id),
        ).fetchone()
        connection.close()
        if not row:
            return jsonify({"saved": False})
        return jsonify({"saved": True, "questionnaire": json.loads(row["questionnaire_json"]),
                        "report": json.loads(row["report_json"]), "updated_at": row["updated_at"]})

    body = request.get_json(silent=True) or {}
    fields = [
        "course", "subjects", "challenging_subjects", "confident_subjects",
        "goals", "upcoming_assessments", "preferred_study_time", "daily_study_hours",
        "learning_style", "other_commitments", "wellbeing_notes"
    ]
    questionnaire = {key: str(body.get(key, "") or "").strip()[:2000] for key in fields}
    if not questionnaire["subjects"]:
        return jsonify({"error": "Please enter at least the subjects you are studying."}), 400
    if not questionnaire["daily_study_hours"]:
        return jsonify({"error": "Please choose a realistic daily study-time range."}), 400
    if not gemini_client:
        return jsonify({"error": "AI analysis is not available because a Gemini API key is not configured. Add GEMINI_API_KEY to your .env file and restart StudyBot."}), 503

    prompt = f"""You are StudyBot, an educational planning assistant. Analyse the student's self-reported information and create a practical, supportive learning report. Do not diagnose the student, make unsupported claims, invent grades/deadlines, or assume a learning style is scientifically fixed. Clearly distinguish what the student reported from recommendations. Use realistic workload and protect sleep, breaks, meals, exercise, and free time. Return ONLY valid JSON in this exact structure:
{{"title":"Personal Learning Analysis","student_summary":"...","strengths":["..."],"focus_areas":["..."],"time_analysis":"...","study_strategy":["..."],"quiz_recommendations":[{{"subject":"...","topic":"...","reason":"...","priority":"High|Medium|Low"}}],"wellbeing_recommendations":["..."],"plan_basis":"..."}}
Quiz recommendations must use only subjects/topics supported by the student's answers. If the student hasn't supplied specific topics, recommend subject-level practice and say the exact topic should be selected by the student. Keep the report concise, specific, and encouraging.
Student's answers (JSON): {json.dumps(questionnaire, ensure_ascii=False)}"""
    try:
        response = gemini_client.models.generate_content(model=GEMINI_MODEL, contents=[prompt])
        raw = (response.text or "").strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE)
        report = json.loads(raw)
        if not isinstance(report, dict) or not report.get("student_summary"):
            raise ValueError("The AI response did not contain a complete student report.")
        for key in ("strengths", "focus_areas", "study_strategy", "quiz_recommendations", "wellbeing_recommendations"):
            if not isinstance(report.get(key), list):
                report[key] = []
        report["generated_at"] = datetime.now().isoformat(timespec="seconds")
        connection = get_db_connection()
        connection.execute("""
            INSERT INTO student_learning_profiles (account_id, profile_id, questionnaire_json, report_json, setup_complete, updated_at)
            VALUES (?, ?, ?, ?, 1, CURRENT_TIMESTAMP)
            ON CONFLICT(profile_id) DO UPDATE SET
                account_id = excluded.account_id,
                questionnaire_json = excluded.questionnaire_json,
                report_json = excluded.report_json,
                setup_complete = 1,
                updated_at = CURRENT_TIMESTAMP
        """, (account_id, profile_id, json.dumps(questionnaire, ensure_ascii=False), json.dumps(report, ensure_ascii=False)))
        connection.commit()
        connection.close()
        return jsonify({"ok": True, "questionnaire": questionnaire, "report": report})
    except Exception as exc:
        print("Student learning analysis error:", exc)
        return jsonify({"error": "StudyBot could not generate the report right now. Your answers remain on this page; please try again. Details: " + str(exc)[:180]}), 502


# ==================================================
# PROFILE PASSWORD
# ==================================================

@app.route(
    "/profile-password/<int:profile_id>",
    methods=["GET", "POST"]
)
def profile_password(profile_id):

    # --------------------------------------------------
    # MAIN ACCOUNT MUST BE LOGGED IN
    # --------------------------------------------------

    if "account_id" not in session:

        return redirect(
            url_for("login")
        )

    connection = get_db_connection()

    profile = connection.execute(
        """
        SELECT *
        FROM profiles
        WHERE id = ?
        AND account_id = ?
        """,
        (
            profile_id,
            session["account_id"]
        )
    ).fetchone()

    connection.close()

    # --------------------------------------------------
    # PROFILE DOES NOT BELONG TO THIS ACCOUNT
    # --------------------------------------------------

    if profile is None:

        return redirect(
            url_for("profile_selection")
        )

    # --------------------------------------------------
    # PASSWORD SUBMISSION
    # --------------------------------------------------

    if request.method == "POST":

        password = (
            request.form.get(
                "password"
            ) or ""
        )

        if check_password_hash(
            profile["password_hash"],
            password
        ):

            # --------------------------------------------------
            # PROFILE IS NOW AUTHENTICATED
            # --------------------------------------------------

            session["profile_id"] = profile["id"]

            session["username"] = profile["username"]

            session["display_name"] = (
                profile["display_name"]
                or profile["username"]
            )

            session.pop(
                "account_only",
                None
            )

            return redirect(
                url_for("home")
            )

        return render_template(
            "profile-password.html",
            profile=profile,
            error=(
                "Incorrect password. "
                "Please try again."
            )
        )

    return render_template(
        "profile-password.html",
        profile=profile
    )

# ==================================================
# PROFILE SETTINGS
# ==================================================

@app.route(
    "/settings",
    methods=["GET", "POST"]
)
def settings():

    # --------------------------------------------------
    # MAIN ACCOUNT MUST BE LOGGED IN
    # --------------------------------------------------

    if "account_id" not in session:

        return redirect(
            url_for("login")
        )

    # --------------------------------------------------
    # A PROFILE MUST BE SELECTED
    # --------------------------------------------------

    if "profile_id" not in session:

        return redirect(
            url_for("profile_selection")
        )

    connection = get_db_connection()

    # --------------------------------------------------
    # GET CURRENT PROFILE
    # --------------------------------------------------

    profile = connection.execute(
        """
        SELECT *
        FROM profiles
        WHERE id = ?
        AND account_id = ?
        """,
        (
            session["profile_id"],
            session["account_id"]
        )
    ).fetchone()

    # --------------------------------------------------
    # PROFILE DOES NOT EXIST
    # --------------------------------------------------

    if profile is None:

        connection.close()

        session.pop("profile_id", None)
        session.pop("username", None)
        session.pop("display_name", None)

        return redirect(
            url_for("profile_selection")
        )

    # --------------------------------------------------
    # SAVE DISPLAY NAME
    # --------------------------------------------------

    if request.method == "POST":

        display_name = (
            request.form.get(
                "display_name"
            ) or ""
        ).strip()

        # --------------------------------------------------
        # DISPLAY NAME CANNOT BE EMPTY
        # --------------------------------------------------

        if not display_name:

            connection.close()

            return render_template(
                "settings.html",
                profile=profile,
                error="Display name cannot be empty."
            )

        # --------------------------------------------------
        # UPDATE PROFILE
        # --------------------------------------------------

        connection.execute(
            """
            UPDATE profiles
            SET display_name = ?
            WHERE id = ?
            AND account_id = ?
            """,
            (
                display_name,
                session["profile_id"],
                session["account_id"]
            )
        )

        connection.commit()

        # --------------------------------------------------
        # UPDATE CURRENT SESSION
        # --------------------------------------------------

        session["display_name"] = display_name

        # --------------------------------------------------
        # GET UPDATED PROFILE
        # --------------------------------------------------

        profile = connection.execute(
            """
            SELECT *
            FROM profiles
            WHERE id = ?
            AND account_id = ?
            """,
            (
                session["profile_id"],
                session["account_id"]
            )
        ).fetchone()

        connection.close()

        return render_template(
            "settings.html",
            profile=profile,
            success="Profile updated successfully."
        )

    connection.close()

    return render_template(
        "settings.html",
        profile=profile
    )


# ==================================================
# DELETE PROFILE
# ==================================================

@app.route(
    "/delete-profile",
    methods=["POST"]
)
def delete_profile():

    # --------------------------------------------------
    # MAIN ACCOUNT MUST BE LOGGED IN
    # --------------------------------------------------

    if "account_id" not in session:

        return redirect(
            url_for("login")
        )

    # --------------------------------------------------
    # A PROFILE MUST BE SELECTED
    # --------------------------------------------------

    if "profile_id" not in session:

        return redirect(
            url_for("profile_selection")
        )

    account_id = session["account_id"]
    profile_id = session["profile_id"]

    connection = get_db_connection()

    # --------------------------------------------------
    # MAKE SURE THE PROFILE BELONGS TO THIS ACCOUNT
    # --------------------------------------------------

    profile = connection.execute(
        """
        SELECT id
        FROM profiles
        WHERE id = ?
        AND account_id = ?
        """,
        (
            profile_id,
            account_id
        )
    ).fetchone()

    # --------------------------------------------------
    # PROFILE DOES NOT EXIST
    # --------------------------------------------------

    if profile is None:

        connection.close()

        return redirect(
            url_for("profile_selection")
        )

    # --------------------------------------------------
    # DELETE CHAT HISTORY FOR THIS PROFILE
    # --------------------------------------------------

    connection.execute(
        """
        DELETE FROM chat_messages
        WHERE profile_id = ?
        AND account_id = ?
        """,
        (
            profile_id,
            account_id
        )
    )

    # --------------------------------------------------
    # DELETE THE PROFILE
    # --------------------------------------------------

    connection.execute(
        """
        DELETE FROM profiles
        WHERE id = ?
        AND account_id = ?
        """,
        (
            profile_id,
            account_id
        )
    )

    connection.commit()
    connection.close()

    # --------------------------------------------------
    # REMOVE PROFILE FROM SESSION
    # --------------------------------------------------

    session.pop(
        "profile_id",
        None
    )

    session.pop(
        "username",
        None
    )

    session.pop(
        "display_name",
        None
    )

    # --------------------------------------------------
    # RETURN TO PROFILE SELECTION
    # --------------------------------------------------

    return redirect(
        url_for("profile_selection")
    )


# ==================================================
# LOGOUT
# ==================================================

@app.route(
    "/logout"
)
def logout():

    # Completely clear the login session.

    session.clear()

    return redirect(
        url_for("login")
    )


# ==================================================
# HOME PAGE
# ==================================================

@app.route("/")
def home():

    # --------------------------------------------------
    # MAIN ACCOUNT MUST BE LOGGED IN
    # --------------------------------------------------

    if "account_id" not in session:

        return redirect(
            url_for("login")
        )

    # --------------------------------------------------
    # PROFILE USER
    # --------------------------------------------------

    if "profile_id" in session:

        display_name = session.get(
            "display_name",
            session.get(
                "username",
                session.get(
                    "account_name",
                    ""
                )
            )
        )

        return render_template(
            "index.html",
            username=display_name,
            profile_id=session["profile_id"]
        )

    # --------------------------------------------------
    # MAIN ACCOUNT WITHOUT PROFILE
    # --------------------------------------------------

    if session.get("account_only"):

        return render_template(
            "index.html",
            username=session.get(
                "account_name",
                ""
            ),
            profile_id=None
        )

    # --------------------------------------------------
    # ACCOUNT LOGGED IN BUT NO MODE SELECTED
    # --------------------------------------------------

    return redirect(
        url_for("profile_choice")
    )


# ==================================================
# ==================================================
# PAPER GENERATOR
# ==================================================

def _make_paper_pdf(topic, questions, include_answers=False, level="University"):
    """Build a downloadable PDF in memory using ReportLab."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        rightMargin=20 * mm, leftMargin=20 * mm,
        topMargin=20 * mm, bottomMargin=18 * mm,
        title=("Answer Paper - " if include_answers else "Question Paper - ") + topic,
        author="StudyBot"
    )
    base_styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "PaperTitle", parent=base_styles["Title"], alignment=TA_CENTER,
        fontName="Helvetica-Bold", fontSize=17, leading=21, spaceAfter=8
    )
    subtitle_style = ParagraphStyle(
        "PaperSubtitle", parent=base_styles["Normal"], alignment=TA_CENTER,
        fontSize=10, leading=14, textColor="#555555", spaceAfter=16
    )
    question_style = ParagraphStyle(
        "Question", parent=base_styles["BodyText"], fontName="Helvetica-Bold",
        fontSize=10.5, leading=15, spaceBefore=9, spaceAfter=5
    )
    body_style = ParagraphStyle(
        "PaperBody", parent=base_styles["BodyText"], fontSize=10,
        leading=14, spaceAfter=5
    )
    small_style = ParagraphStyle(
        "SmallPaper", parent=base_styles["BodyText"], fontSize=9,
        leading=12, textColor="#555555", spaceAfter=4
    )

    story = [
        Paragraph("ANSWER PAPER" if include_answers else "QUESTION PAPER", title_style),
        Paragraph(escape(topic), subtitle_style),
    ]
    if include_answers:
        story.append(Paragraph("Model answers and suggested marking guidance", small_style))
    else:
        story.extend([
            Paragraph("Level: " + escape(level), small_style),
            Paragraph("Name: ____________________________________    Date: __________________", small_style),
            Spacer(1, 8),
            Paragraph("Instructions: Answer all questions. Show your working for calculation questions.", body_style),
            Spacer(1, 6),
        ])

    for idx, q in enumerate(questions, start=1):
        question = str(q.get("question", "")).strip()
        marks = q.get("marks", 1)
        try:
            marks = int(marks)
        except (TypeError, ValueError):
            marks = 1
        block = [Paragraph(f"Q{idx}. {escape(question)}  <font size='9'>[{marks} marks]</font>", question_style)]
        options = q.get("options")
        if isinstance(options, list):
            for opt_i, option in enumerate(options):
                block.append(Paragraph(f"{chr(65 + opt_i)}. {escape(str(option))}", body_style))
        if include_answers:
            answer = str(q.get("answer", "No answer supplied.")).strip()
            explanation = str(q.get("explanation", "")).strip()
            block.append(Paragraph("Answer: " + escape(answer).replace("\n", "<br/>"), body_style))
            if explanation:
                block.append(Paragraph("Explanation / marking guidance: " + escape(explanation).replace("\n", "<br/>"), body_style))
        else:
            # Leave writing room on the question paper.
            if marks >= 4:
                for _ in range(4):
                    block.append(Spacer(1, 9))
                    block.append(Paragraph("________________________________________________________________________________", small_style))
            elif marks >= 2:
                for _ in range(2):
                    block.append(Spacer(1, 9))
                    block.append(Paragraph("________________________________________________________________________________", small_style))
        story.append(KeepTogether(block))
        story.append(Spacer(1, 5))

    def add_page_number(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.drawCentredString(A4[0] / 2, 10 * mm, f"StudyBot  |  Page {doc.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=add_page_number, onLaterPages=add_page_number)
    buffer.seek(0)
    return buffer.getvalue()


@app.route("/paper-generator")
def paper_generator():
    if "profile_id" not in session:
        return redirect(url_for("login"))
    return render_template(
        "paper_generator.html",
        username=session.get("display_name", session.get("username", "")),
        profile_id=session.get("profile_id")
    )


@app.route("/api/paper-history")
def paper_history_api():
    if "account_id" not in session or "profile_id" not in session:
        return jsonify({"error": "Please select a profile first."}), 401
    connection = get_db_connection()
    rows = connection.execute("""
        SELECT id, topic, level, difficulty, question_type, question_count, created_at
        FROM generated_papers
        WHERE account_id = ? AND profile_id = ?
        ORDER BY id DESC
    """, (session["account_id"], session["profile_id"])).fetchall()
    connection.close()
    return jsonify({"papers": [dict(row) for row in rows]})


@app.route("/api/paper-history/<int:paper_id>")
def paper_history_detail_api(paper_id):
    if "account_id" not in session or "profile_id" not in session:
        return jsonify({"error": "Please select a profile first."}), 401
    connection = get_db_connection()
    row = connection.execute("""
        SELECT * FROM generated_papers
        WHERE id = ? AND account_id = ? AND profile_id = ?
    """, (paper_id, session["account_id"], session["profile_id"])).fetchone()
    connection.close()
    if row is None:
        return jsonify({"error": "Paper not found in this profile's history."}), 404
    paper = dict(row)
    questions = json.loads(paper.pop("questions_json"))
    question_pdf = _make_paper_pdf(paper["topic"], questions, include_answers=False, level=paper["level"])
    answer_pdf = _make_paper_pdf(paper["topic"], questions, include_answers=True, level=paper["level"])
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", paper["topic"]).strip("_")[:45] or "StudyBot_Paper"
    paper.update({
        "question_pdf": base64.b64encode(question_pdf).decode("ascii"),
        "answer_pdf": base64.b64encode(answer_pdf).decode("ascii"),
        "question_filename": f"{safe}_Question_Paper.pdf",
        "answer_filename": f"{safe}_Answer_Paper.pdf"
    })
    return jsonify(paper)


@app.route("/generate-paper", methods=["POST"])
def generate_paper_route():
    if "profile_id" not in session:
        return jsonify({"error": "Please select a profile first."}), 401
    if not gemini_client:
        return jsonify({"error": "Gemini API key is not configured. Check your .env file."}), 503

    data = request.get_json(silent=True) or {}
    topic = str(data.get("topic") or "").strip()
    level = str(data.get("level") or "University").strip()
    difficulty = str(data.get("difficulty") or "Mixed").strip()
    question_type = str(data.get("question_type") or "Mixed questions").strip()
    try:
        question_count = int(data.get("question_count", 10))
    except (TypeError, ValueError):
        return jsonify({"error": "Choose a valid number of questions."}), 400

    if not topic:
        return jsonify({"error": "Please enter a topic."}), 400
    if len(topic) > 250:
        return jsonify({"error": "Please keep the topic under 250 characters."}), 400
    if question_count not in (5, 10, 15, 20):
        return jsonify({"error": "Choose 5, 10, 15, or 20 questions."}), 400
    if level not in ("School", "University", "Professional"):
        return jsonify({"error": "Choose a valid study level."}), 400
    if difficulty not in ("Easy", "Medium", "Hard", "Mixed"):
        return jsonify({"error": "Choose a valid difficulty."}), 400
    if question_type not in ("Mixed questions", "MCQs", "Structured questions", "Calculation questions", "Essay questions"):
        return jsonify({"error": "Choose a valid question type."}), 400

    prompt = f"""Create a complete practice examination paper and its answer key.
Topic: {topic}
Study level: {level}
Difficulty: {difficulty}
Question type: {question_type}
Number of questions: exactly {question_count}

Return ONLY valid JSON with this shape:
{{"questions":[{{"question":"...","options":["..."],"marks":2,"answer":"...","explanation":"..."}}]}}
Rules:
- Produce exactly {question_count} distinct, well-written questions focused on the topic.
- Each question must have a correct, complete answer and a concise explanation or marking guidance.
- For MCQs, include 4 options and make the answer identify the correct option and its text. For other types, omit options or use an empty list.
- Assign reasonable positive integer marks. Use structured multi-step calculations if appropriate for the topic.
- Match the selected level and difficulty. Do not refer to unavailable materials.
- JSON strings must be correctly escaped. Do not include Markdown fences or text outside JSON."""

    try:
        response = gemini_client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config={"response_mime_type": "application/json"}
        )
        raw_text = (response.text or "").strip()
        if raw_text.startswith("```"):
            raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE)
        generated = json.loads(raw_text)
        questions = generated.get("questions", [])
        if not isinstance(questions, list) or len(questions) != question_count:
            raise ValueError("The AI did not return the requested number of questions.")
        for q in questions:
            if not isinstance(q, dict) or not str(q.get("question", "")).strip() or not str(q.get("answer", "")).strip():
                raise ValueError("One or more questions did not include an answer.")
            q.setdefault("marks", 1)
            q.setdefault("explanation", "")

        connection = get_db_connection()
        connection.execute("""
            INSERT INTO generated_papers
                (account_id, profile_id, topic, level, difficulty,
                 question_type, question_count, questions_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            session["account_id"], session["profile_id"], topic, level,
            difficulty, question_type, len(questions),
            json.dumps(questions, ensure_ascii=False)
        ))
        connection.commit()
        connection.close()

        question_pdf = _make_paper_pdf(topic, questions, include_answers=False, level=level)
        answer_pdf = _make_paper_pdf(topic, questions, include_answers=True, level=level)
        safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", topic).strip("_")[:45] or "StudyBot_Paper"
        return jsonify({
            "topic": topic,
            "question_filename": f"{safe_name}_Question_Paper.pdf",
            "answer_filename": f"{safe_name}_Answer_Paper.pdf",
            "question_pdf": base64.b64encode(question_pdf).decode("ascii"),
            "answer_pdf": base64.b64encode(answer_pdf).decode("ascii"),
            "question_count": len(questions)
        })
    except Exception as error:
        print("Paper generation error:", repr(error))
        return jsonify({"error": "StudyBot couldn't generate the paper this time. Check the terminal for details and try again."}), 500


# WEEK REPORT PAGE
# ==================================================

@app.route(
    "/week-report"
)
def week_report():

    # --------------------------------------------------
    # WEEK REPORT CURRENTLY REQUIRES A PROFILE
    # --------------------------------------------------

    if "profile_id" not in session:

        return redirect(
            url_for("login")
        )

    return render_template(
        "week-report.html",
        username=session.get(
            "display_name",
            session.get(
                "username",
                ""
            )
        ),
        profile_id=session.get("profile_id")
    )


# ==================================================
# QUIZ PAGE
# ==================================================

@app.route(
    "/quiz"
)
def quiz():

    # --------------------------------------------------
    # QUIZ CURRENTLY REQUIRES A PROFILE
    # --------------------------------------------------

    if "profile_id" not in session:

        return redirect(
            url_for("login")
        )

    return render_template(
        "quiz.html",
        username=session.get(
            "display_name",
            session.get(
                "username",
                ""
            )
        ),
        profile_id=session.get("profile_id")
    )


# ==================================================
# GENERATE QUIZ API
# ==================================================

@app.route(
    "/generate-quiz",
    methods=["POST"]
)
def generate_quiz_route():

    # --------------------------------------------------
    # MAKE SURE A PROFILE IS LOGGED IN
    # --------------------------------------------------

    if "profile_id" not in session:

        return jsonify({

            "error":
                "Please select a profile first."

        }), 401

    data = request.get_json(
        silent=True
    ) or {}

    topic = (
        data.get("topic") or ""
    ).strip()

    difficulty = (
        data.get("difficulty")
        or "Basic"
    ).strip()

    try:

        question_count = int(
            data.get(
                "question_count",
                5
            )
        )

    except (
        TypeError,
        ValueError
    ):

        return jsonify({

            "error":
                "Invalid question count."

        }), 400

    # --------------------------------------------------
    # VALIDATE TOPIC
    # --------------------------------------------------

    if not topic:

        return jsonify({

            "error":
                "Please enter a topic."

        }), 400

    # --------------------------------------------------
    # VALIDATE QUESTION COUNT
    # --------------------------------------------------

    if question_count not in [
        5,
        10,
        15
    ]:

        return jsonify({

            "error":
                "Question count must be 5, 10, or 15."

        }), 400

    # --------------------------------------------------
    # VALIDATE DIFFICULTY
    # --------------------------------------------------

    allowed_difficulties = [

        "Basic",
        "Intermediate",
        "Hard I",
        "Hard II",
        "Hard III"

    ]

    if difficulty not in allowed_difficulties:

        return jsonify({

            "error":
                "Invalid difficulty level."

        }), 400

    # --------------------------------------------------
    # GENERATE QUIZ
    # --------------------------------------------------

    try:

        questions, provider = generate_quiz(

            topic,

            question_count,

            difficulty

        )

        return jsonify({

            "topic":
                topic,

            "difficulty":
                difficulty,

            "question_count":
                len(questions),

            "questions":
                questions,

            "provider":
                provider

        })

    except Exception as error:

        print(
            "Quiz generation error:",
            error
        )

        return jsonify({

            "error":
                "Could not generate the quiz right now. "
                "Please try again."

        }), 500


# ==================================================
# PROFILE CHAT HISTORY API
# ==================================================

@app.route(
    "/api/chats",
    methods=["GET"]
)
def get_profile_chats():

    if "account_id" not in session or "profile_id" not in session:

        return jsonify({
            "error": "Please select a study profile first."
        }), 401

    connection = get_db_connection()

    rows = connection.execute(
        """
        SELECT chat_id, role, message, emotion, job_id, created_at
        FROM chat_messages
        WHERE account_id = ?
        AND profile_id = ?
        ORDER BY created_at, id
        """,
        (
            session["account_id"],
            session["profile_id"]
        )
    ).fetchall()

    connection.close()

    chats = {}

    for row in rows:

        chat_id = row["chat_id"]

        if chat_id not in chats:
            chats[chat_id] = {
                "id": chat_id,
                "title": "New Chat",
                "messages": []
            }

        chats[chat_id]["messages"].append({
            "role": row["role"],
            "text": row["message"],
            "emotion": row["emotion"],
            "jobId": row["job_id"],
            "timestamp": row["created_at"]
        })

        if (
            chats[chat_id]["title"] == "New Chat"
            and row["role"] == "user"
        ):
            title = row["message"][:35]
            if len(row["message"]) > 35:
                title += "..."
            chats[chat_id]["title"] = title

    return jsonify({
        "chats": list(chats.values())
    })


@app.route(
    "/api/chats/<chat_id>",
    methods=["DELETE"]
)
def delete_profile_chat(chat_id):

    if "account_id" not in session or "profile_id" not in session:

        return jsonify({
            "error": "Please select a study profile first."
        }), 401

    connection = get_db_connection()

    connection.execute(
        """
        DELETE FROM chat_messages
        WHERE account_id = ?
        AND profile_id = ?
        AND chat_id = ?
        """,
        (
            session["account_id"],
            session["profile_id"],
            chat_id
        )
    )

    connection.commit()
    connection.close()

    return jsonify({"success": True})


# ==================================================
# CHAT API
#
# START BACKGROUND JOB
# ==================================================

@app.route(
    "/chat",
    methods=["POST"]
)
def chat():

    # --------------------------------------------------
    # A STUDY PROFILE MUST BE SELECTED
    # --------------------------------------------------

    if "account_id" not in session or "profile_id" not in session:

        return jsonify({

            "error":
                "Please select a study profile first."

        }), 401

    data = request.get_json(
        silent=True
    ) or {}

    message = (
        data.get("message") or ""
    ).strip()

    chat_id = (
        data.get("chat_id") or ""
    ).strip()

    if not chat_id:

        return jsonify({
            "error": "A chat ID is required."
        }), 400

    # --------------------------------------------------
    # GET CONVERSATION HISTORY
    # --------------------------------------------------

    history = prepare_history(
        data.get(
            "history",
            []
        )
    )

    # --------------------------------------------------
    # CHECK MESSAGE
    # --------------------------------------------------

    if not message:

        return jsonify({

            "error":
                "Please enter a question first."

        }), 400

    # --------------------------------------------------
    # CREATE UNIQUE JOB ID
    # --------------------------------------------------

    job_id = str(
        uuid.uuid4()
    )

    # --------------------------------------------------
    # SAVE USER MESSAGE UNDER THE ACTIVE PROFILE
    # --------------------------------------------------

    connection = get_db_connection()

    connection.execute(
        """
        INSERT INTO chat_messages (
            account_id,
            profile_id,
            chat_id,
            role,
            message,
            emotion,
            job_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            session["account_id"],
            session["profile_id"],
            chat_id,
            "user",
            message,
            None,
            job_id
        )
    )

    connection.commit()
    connection.close()

    # --------------------------------------------------
    # SAVE INITIAL JOB STATUS
    # --------------------------------------------------

    ai_jobs[job_id] = {
    "status": "processing",
    "account_id": session["account_id"],
    "profile_id": session["profile_id"]
}

    # --------------------------------------------------
    # START AI IN BACKGROUND
    # --------------------------------------------------

    executor.submit(

        run_ai_job,

        job_id,

        message,

        history,

        session["account_id"],

        session["profile_id"],

        chat_id

    )

    print(
        f"Background AI job created: {job_id}"
    )

    # --------------------------------------------------
    # RETURN JOB ID IMMEDIATELY
    # --------------------------------------------------

    return jsonify({

        "job_id":
            job_id,

        "status":
            "processing"

    })


# ==================================================
# CHECK AI JOB STATUS
# ==================================================

@app.route(
    "/chat-status/<job_id>",
    methods=["GET"]
)
def chat_status(
    job_id
):

    # --------------------------------------------------
    # A STUDY PROFILE MUST BE SELECTED
    # --------------------------------------------------

    if "account_id" not in session or "profile_id" not in session:

        return jsonify({

            "error":
                "Please select a study profile first."

        }), 401

    job = ai_jobs.get(
        job_id
    )

    # --------------------------------------------------
    # JOB DOESN'T EXIST
    # --------------------------------------------------

    if job is None:

        return jsonify({

            "status":
                "not_found"

        }), 404

    if (
        job.get("account_id") != session["account_id"]
        or job.get("profile_id") != session["profile_id"]
    ):

        return jsonify({
            "error": "This chat does not belong to the active profile."
        }), 403

    # --------------------------------------------------
    # JOB STILL PROCESSING
    # --------------------------------------------------

    if job["status"] == "processing":

        return jsonify({

            "status":
                "processing"

        })

    # --------------------------------------------------
    # JOB COMPLETED OR FAILED
    # --------------------------------------------------

    return jsonify({

        "status":
            job["status"],

        "reply":
            job.get(
                "reply",
                ""
            ),

        "emotion":
            job.get(
                "emotion",
                "neutral"
            ),

        "provider":
            job.get(
                "provider",
                "None"
            )

    })


# ==================================================
# RUN FLASK
# ==================================================


# ==================================================
# WEEKLY QUIZ SCHEDULER
# ==================================================
# Schedules and generated quiz runs are stored in the existing SQLite DB.
# A lightweight worker checks due schedules while StudyBot is running.

def initialize_schedule_tables():
    connection = get_db_connection()
    connection.execute("""
        CREATE TABLE IF NOT EXISTS weekly_quiz_schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            profile_id INTEGER NOT NULL,
            topic TEXT NOT NULL,
            difficulty TEXT NOT NULL DEFAULT 'Basic',
            question_count INTEGER NOT NULL DEFAULT 5,
            weekday INTEGER NOT NULL,
            run_time TEXT NOT NULL,
            next_run_at TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (account_id) REFERENCES accounts(id),
            FOREIGN KEY (profile_id) REFERENCES profiles(id)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS weekly_quiz_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            schedule_id INTEGER NOT NULL,
            account_id INTEGER NOT NULL,
            profile_id INTEGER NOT NULL,
            topic TEXT NOT NULL,
            difficulty TEXT NOT NULL,
            question_count INTEGER NOT NULL,
            questions_json TEXT,
            status TEXT NOT NULL DEFAULT 'generated',
            message TEXT,
            scheduled_for TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (schedule_id) REFERENCES weekly_quiz_schedules(id),
            FOREIGN KEY (account_id) REFERENCES accounts(id),
            FOREIGN KEY (profile_id) REFERENCES profiles(id)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS manual_quiz_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            profile_id INTEGER NOT NULL,
            topic TEXT NOT NULL,
            difficulty TEXT NOT NULL,
            question_count INTEGER NOT NULL,
            questions_json TEXT NOT NULL,
            scheduled_date TEXT,
            scheduled_time TEXT,
            status TEXT NOT NULL DEFAULT 'Generated',
            score INTEGER,
            percentage REAL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            completed_at TEXT,
            FOREIGN KEY (account_id) REFERENCES accounts(id),
            FOREIGN KEY (profile_id) REFERENCES profiles(id)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS uploaded_study_plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            profile_id INTEGER NOT NULL,
            source_filename TEXT NOT NULL,
            plan_json TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (account_id) REFERENCES accounts(id),
            FOREIGN KEY (profile_id) REFERENCES profiles(id)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS pending_study_plan_extractions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            profile_id INTEGER NOT NULL,
            source_filename TEXT NOT NULL,
            extraction_json TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (account_id) REFERENCES accounts(id),
            FOREIGN KEY (profile_id) REFERENCES profiles(id)
        )
    """)
    connection.execute("CREATE INDEX IF NOT EXISTS idx_uploaded_study_plans_profile ON uploaded_study_plans(account_id, profile_id, created_at)")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_weekly_schedule_due ON weekly_quiz_schedules(active, next_run_at)")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_weekly_runs_profile ON weekly_quiz_runs(profile_id, created_at)")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_manual_quizzes_profile ON manual_quiz_records(account_id, profile_id, created_at)")
    connection.commit()
    connection.close()


def _next_weekly_datetime(weekday, run_time, from_time=None):
    now = from_time or datetime.now()
    hour, minute = [int(part) for part in run_time.split(":", 1)]
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    days_ahead = (int(weekday) - now.weekday()) % 7
    candidate += timedelta(days=days_ahead)
    if candidate <= now:
        candidate += timedelta(days=7)
    return candidate


def _weekly_scheduler_loop():
    while True:
        try:
            connection = get_db_connection()
            now_text = datetime.now().isoformat(timespec="seconds")
            due = connection.execute(
                "SELECT * FROM weekly_quiz_schedules WHERE active = 1 AND next_run_at <= ? ORDER BY next_run_at LIMIT 10",
                (now_text,)
            ).fetchall()
            connection.close()
            for schedule in due:
                # Claim this occurrence first to avoid duplicate processing by this worker.
                old_next = schedule["next_run_at"]
                next_run = _next_weekly_datetime(schedule["weekday"], schedule["run_time"])
                conn = get_db_connection()
                changed = conn.execute(
                    "UPDATE weekly_quiz_schedules SET next_run_at = ? WHERE id = ? AND active = 1 AND next_run_at = ?",
                    (next_run.isoformat(timespec="seconds"), schedule["id"], old_next)
                ).rowcount
                conn.commit()
                conn.close()
                if not changed:
                    continue
                try:
                    questions, provider = generate_quiz(
                        schedule["topic"], schedule["question_count"], schedule["difficulty"]
                    )
                    if not isinstance(questions, list) or not questions:
                        raise ValueError("The quiz provider returned no questions.")
                    status, payload, message = "generated", json.dumps(questions, ensure_ascii=False), f"Quiz generated using {provider}."
                except Exception as exc:
                    status, payload, message = "failed", None, str(exc)[:500]
                conn = get_db_connection()
                conn.execute("""
                    INSERT INTO weekly_quiz_runs
                    (schedule_id, account_id, profile_id, topic, difficulty, question_count, questions_json, status, message, scheduled_for)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (schedule["id"], schedule["account_id"], schedule["profile_id"], schedule["topic"], schedule["difficulty"], schedule["question_count"], payload, status, message, old_next))
                conn.commit()
                conn.close()
        except Exception as exc:
            print("Weekly quiz scheduler error:", exc)
        time.sleep(20)


initialize_schedule_tables()


@app.route("/api/uploaded-study-plan", methods=["GET", "POST"])
def uploaded_study_plan_api():
    if "profile_id" not in session or "account_id" not in session:
        return jsonify({"error": "Please select a profile first."}), 401
    account_id, profile_id = session["account_id"], session["profile_id"]

    if request.method == "GET":
        conn = get_db_connection()
        row = conn.execute("""
            SELECT id, source_filename, plan_json, created_at
            FROM uploaded_study_plans
            WHERE account_id = ? AND profile_id = ?
            ORDER BY id DESC LIMIT 1
        """, (account_id, profile_id)).fetchone()
        if not row:
            conn.close()
            return jsonify({"plan": None})
        plan = json.loads(row["plan_json"])
        changed = False
        for item in plan.get("weekly_plan", []):
            if not item.get("id"):
                item["id"] = uuid.uuid4().hex
                changed = True
            if "completed" not in item:
                item["completed"] = False
                changed = True
        if changed:
            conn.execute("UPDATE uploaded_study_plans SET plan_json = ? WHERE id = ?", (json.dumps(plan, ensure_ascii=False), row["id"]))
            conn.commit()
        conn.close()
        return jsonify({"id": row["id"], "source_filename": row["source_filename"], "created_at": row["created_at"], "plan": plan})

    # Stage 1: read the uploaded file and extract fixed commitments only.
    upload = request.files.get("schedule_file")
    if not upload or not upload.filename:
        return jsonify({"error": "Choose your timetable file first."}), 400
    filename = os.path.basename(upload.filename)
    extension = os.path.splitext(filename)[1].lower()
    mime_by_ext = {
        ".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg", ".webp": "image/webp",
    }
    spreadsheet_extensions = {".xlsx", ".csv"}
    if extension not in mime_by_ext and extension not in spreadsheet_extensions:
        return jsonify({"error": "Supported files: PDF, PNG, JPG, JPEG, WEBP, Excel (.xlsx), and CSV (.csv). For older .xls files, save a copy as .xlsx first."}), 400
    file_bytes = upload.read()
    if not file_bytes:
        return jsonify({"error": "The selected file is empty."}), 400
    if len(file_bytes) > 12 * 1024 * 1024:
        return jsonify({"error": "Please keep the timetable file under 12 MB."}), 400
    if not gemini_client:
        return jsonify({"error": "Schedule reading needs a configured Gemini API key in your .env file."}), 503

    spreadsheet_text = None
    if extension == ".xlsx":
        try:
            from openpyxl import load_workbook
            workbook = load_workbook(BytesIO(file_bytes), read_only=True, data_only=True)
            sections, remaining_chars = [], 45000
            for sheet in workbook.worksheets:
                lines = [f"WORKSHEET: {sheet.title}"]
                for row in sheet.iter_rows(values_only=True):
                    values = ["" if value is None else str(value).strip() for value in row]
                    if not any(values):
                        continue
                    lines.append(" | ".join(values))
                    if sum(len(line) + 1 for line in lines) >= remaining_chars:
                        lines.append("[Spreadsheet content truncated due to size]")
                        break
                section = "\n".join(lines)
                sections.append(section)
                remaining_chars -= len(section)
                if remaining_chars <= 0:
                    break
            workbook.close()
            spreadsheet_text = "\n\n".join(sections)[:45000]
            if not spreadsheet_text.strip():
                return jsonify({"error": "The Excel workbook appears to be empty. Add timetable data and try again."}), 400
        except ImportError:
            return jsonify({"error": "Excel reading needs openpyxl. Install it in the Python environment used to run StudyBot: python -m pip install openpyxl"}), 503
        except Exception as exc:
            return jsonify({"error": "I couldn't read this Excel workbook. Make sure it is a valid .xlsx file. " + str(exc)[:180]}), 400
    elif extension == ".csv":
        try:
            import csv
            import io
            decoded = file_bytes.decode("utf-8-sig")
            spreadsheet_text = "\n".join(" | ".join(row) for row in csv.reader(io.StringIO(decoded)))[:45000]
            if not spreadsheet_text.strip():
                return jsonify({"error": "The CSV file appears to be empty."}), 400
        except Exception as exc:
            return jsonify({"error": "I couldn't read this CSV file. Save it as UTF-8 CSV and try again. " + str(exc)[:180]}), 400

    extraction_prompt = """Read the uploaded student's timetable and extract ONLY fixed classes and commitments that are explicitly supported by the file. Do not create study sessions or quizzes at this stage. For spreadsheets, interpret worksheet names, headings, rows, weekdays, times, subjects, and dates. For PDF/images, read the timetable grid carefully. If a weekday or time is uncertain, do not guess it; explain the uncertainty in notes. Use 24-hour HH:MM times and day names Monday through Sunday. Return ONLY valid JSON with exactly this structure:
{"source_summary":"brief summary","notes":["uncertainties"],"commitments":[{"day":"Monday","start":"09:00","end":"10:00","activity":"Engineering Mechanics lecture","kind":"class"}]}
The kind must be either class or commitment. Only include entries with a readable weekday and valid start/end time. If no entries can be confidently extracted, return an empty commitments array and explain why in notes. Do not invent details."""
    try:
        if spreadsheet_text is not None:
            contents = [extraction_prompt, f"Extracted spreadsheet contents from {filename}:\n\n{spreadsheet_text}"]
        else:
            contents = [extraction_prompt, types.Part.from_bytes(data=file_bytes, mime_type=mime_by_ext[extension])]
        response = gemini_client.models.generate_content(model=GEMINI_MODEL, contents=contents)
        raw = (response.text or "").strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE)
        extracted = json.loads(raw)
        if not isinstance(extracted, dict) or not isinstance(extracted.get("commitments"), list):
            raise ValueError("The AI response did not contain a commitments list.")
        allowed_days = {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"}
        commitments = []
        for item in extracted["commitments"]:
            if not isinstance(item, dict) or item.get("day") not in allowed_days:
                continue
            try:
                start = datetime.strptime(str(item.get("start", "")), "%H:%M").strftime("%H:%M")
                end = datetime.strptime(str(item.get("end", "")), "%H:%M").strftime("%H:%M")
            except ValueError:
                continue
            if start >= end:
                continue
            commitments.append({
                "day": item["day"], "start": start, "end": end,
                "activity": str(item.get("activity") or "Class / commitment")[:200],
                "kind": item.get("kind") if item.get("kind") in {"class", "commitment"} else "class",
            })
        extracted = {
            "source_summary": str(extracted.get("source_summary") or "Uploaded timetable")[:500],
            "notes": [str(note)[:300] for note in extracted.get("notes", [])[:10]] if isinstance(extracted.get("notes", []), list) else [],
            "commitments": commitments,
        }
        conn = get_db_connection()
        cur = conn.execute("""
            INSERT INTO pending_study_plan_extractions (account_id, profile_id, source_filename, extraction_json)
            VALUES (?, ?, ?, ?)
        """, (account_id, profile_id, filename, json.dumps(extracted, ensure_ascii=False)))
        draft_id = cur.lastrowid
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "draft_id": draft_id, "source_filename": filename, **extracted})
    except Exception as exc:
        print("Timetable extraction error:", exc)
        return jsonify({"error": "I couldn't extract the timetable. Check that the file is readable and try again. Details: " + str(exc)[:250]}), 500


@app.route("/api/confirm-study-plan", methods=["POST"])
def confirm_study_plan_api():
    if "profile_id" not in session or "account_id" not in session:
        return jsonify({"error": "Please select a profile first."}), 401
    if not gemini_client:
        return jsonify({"error": "Plan generation needs a configured Gemini API key in your .env file."}), 503
    account_id, profile_id = session["account_id"], session["profile_id"]
    body = request.get_json(silent=True) or {}
    try:
        draft_id = int(body.get("draft_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "Please upload and review a timetable first."}), 400

    conn = get_db_connection()
    draft = conn.execute("""
        SELECT * FROM pending_study_plan_extractions
        WHERE id = ? AND account_id = ? AND profile_id = ?
    """, (draft_id, account_id, profile_id)).fetchone()
    conn.close()
    if not draft:
        return jsonify({"error": "This timetable review has expired. Please upload the file again."}), 404

    submitted = body.get("commitments", [])
    if not isinstance(submitted, list) or len(submitted) > 200:
        return jsonify({"error": "Please check the commitments list and try again."}), 400
    allowed_days = {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"}
    commitments = []
    for item in submitted:
        if not isinstance(item, dict) or item.get("day") not in allowed_days:
            continue
        try:
            start = datetime.strptime(str(item.get("start", "")), "%H:%M").strftime("%H:%M")
            end = datetime.strptime(str(item.get("end", "")), "%H:%M").strftime("%H:%M")
        except ValueError:
            return jsonify({"error": "Every commitment needs a valid start and end time."}), 400
        if start >= end:
            return jsonify({"error": "A commitment's end time must be later than its start time."}), 400
        activity = str(item.get("activity") or "").strip()
        if not activity:
            return jsonify({"error": "Please give every commitment an activity name."}), 400
        commitments.append({"day": item["day"], "start": start, "end": end, "activity": activity[:200],
                            "kind": item.get("kind") if item.get("kind") in {"class", "commitment"} else "class"})

    for index, item in enumerate(commitments):
        for other in commitments[:index]:
            if item["day"] == other["day"] and item["start"] < other["end"] and other["start"] < item["end"]:
                return jsonify({"error": f"Two confirmed commitments overlap on {item['day']}. Please correct the times before generating your plan."}), 400

    extraction = json.loads(draft["extraction_json"])
    learning_connection = get_db_connection()
    learning_row = learning_connection.execute(
        "SELECT questionnaire_json, report_json FROM student_learning_profiles WHERE account_id = ? AND profile_id = ?",
        (account_id, profile_id),
    ).fetchone()
    learning_connection.close()
    learning_context = "No saved student analysis report is available. Use only the confirmed commitments and general educational best practices."
    if learning_row:
        learning_context = json.dumps({
            "questionnaire": json.loads(learning_row["questionnaire_json"]),
            "analysis_report": json.loads(learning_row["report_json"]),
        }, ensure_ascii=False)
    plan_prompt = f"""Create a balanced, realistic weekly study plan for an undergraduate student using the FIXED COMMITMENTS CONFIRMED BY THE USER below. These entries are authoritative; do not alter them or schedule anything over them. Add manageable study sessions, assignment/homework blocks, spaced revision and active-recall quiz sessions in free periods. Protect time for meals, short breaks, exercise, hobbies and genuine free time. Do not schedule sleep; assume sleep is protected roughly 22:30–07:00. Keep most focused sessions 25–60 minutes, add breaks between long sessions, and avoid overloading any day. Prioritise difficult subjects and deadlines only when supported by the confirmed data; do not invent assignment deadlines or class information. Include a reasonable plan for all seven days, but keep weekends lighter and preserve some unscheduled buffer time. Use 24-hour local time and day names Monday through Sunday. Return ONLY valid JSON with structure {{\"source_summary\":\"brief summary\",\"notes\":[\"assumptions\"],\"weekly_plan\":[{{\"day\":\"Monday\",\"start\":\"16:00\",\"end\":\"17:00\",\"activity\":\"Study: Engineering Mechanics\",\"kind\":\"study\"}}]}}. Suggested kind values may be class, commitment, study, revision, quiz, assignment, homework, break, meal, exercise, hobby, or free. Include only suggested entries in weekly_plan; the server will insert the user's confirmed fixed commitments separately. Do not duplicate a confirmed class or commitment. Use a useful but manageable number of entries, and never intentionally overlap activities.

Confirmed commitments (JSON): {json.dumps(commitments, ensure_ascii=False)}
Original timetable summary: {extraction.get('source_summary', '')}
Original extraction notes: {json.dumps(extraction.get('notes', []), ensure_ascii=False)}
Student questionnaire and AI learning report (use this to prioritise subjects and quiz sessions; do not invent facts): {learning_context}"""
    try:
        response = gemini_client.models.generate_content(model=GEMINI_MODEL, contents=[plan_prompt])
        raw = (response.text or "").strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE)
        generated = json.loads(raw)
        if not isinstance(generated, dict) or not isinstance(generated.get("weekly_plan"), list):
            raise ValueError("The AI response did not contain a weekly plan.")

        day_order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        allowed_kinds = {"study", "revision", "quiz", "assignment", "homework", "break", "meal", "exercise", "hobby", "free"}
        fixed_entries = []
        for item in commitments:
            fixed_entries.append({**item, "id": uuid.uuid4().hex, "based_on_upload": True, "completed": False})
        # Fixed commitments always win. Drop any suggested entry that overlaps a confirmed commitment
        # or an already accepted suggested entry on the same day.
        accepted = []
        suggested = []
        for item in generated["weekly_plan"]:
            if not isinstance(item, dict) or item.get("day") not in allowed_days:
                continue
            try:
                start = datetime.strptime(str(item.get("start", "")), "%H:%M").strftime("%H:%M")
                end = datetime.strptime(str(item.get("end", "")), "%H:%M").strftime("%H:%M")
            except ValueError:
                continue
            if start >= end:
                continue
            kind = item.get("kind") if item.get("kind") in allowed_kinds else "study"
            candidate = {"day": item["day"], "start": start, "end": end,
                         "activity": str(item.get("activity") or "Study session")[:200],
                         "kind": kind, "based_on_upload": False, "id": uuid.uuid4().hex, "completed": False}
            def overlaps(a, b):
                return a["day"] == b["day"] and a["start"] < b["end"] and b["start"] < a["end"]
            if any(overlaps(candidate, fixed) for fixed in fixed_entries):
                continue
            if any(overlaps(candidate, existing) for existing in accepted):
                continue
            accepted.append(candidate)
        # Sort all accepted items in weekly calendar order.
        clean_entries = fixed_entries + accepted
        clean_entries.sort(key=lambda x: (day_order.index(x["day"]), x["start"], x["end"]))
        if not clean_entries:
            raise ValueError("No usable activities were returned. Please try confirming your timetable again.")
        plan = {
            "source_summary": str(generated.get("source_summary") or extraction.get("source_summary") or "Weekly study plan")[:500],
            "notes": [str(n)[:300] for n in generated.get("notes", [])[:10]] if isinstance(generated.get("notes", []), list) else [],
            "weekly_plan": clean_entries,
        }
        # Include any original extraction notes so the student can see uncertainties.
        for note in extraction.get("notes", []):
            if note not in plan["notes"] and len(plan["notes"]) < 10:
                plan["notes"].append(str(note)[:300])
        conn = get_db_connection()
        cur = conn.execute("""
            INSERT INTO uploaded_study_plans (account_id, profile_id, source_filename, plan_json)
            VALUES (?, ?, ?, ?)
        """, (account_id, profile_id, draft["source_filename"], json.dumps(plan, ensure_ascii=False)))
        saved_id = cur.lastrowid
        weekday_numbers = {day: index for index, day in enumerate(day_order)}
        created_quiz_schedules = 0
        for item in clean_entries:
            if item["kind"] != "quiz":
                continue
            quiz_topic = re.sub(r"^(practice\s+)?quiz\s*:?\s*", "", item["activity"], flags=re.IGNORECASE).strip() or item["activity"]
            next_run = _next_weekly_datetime(weekday_numbers[item["day"]], item["start"]).isoformat(timespec="seconds")
            conn.execute("""
                INSERT INTO weekly_quiz_schedules
                (account_id, profile_id, topic, difficulty, question_count, weekday, run_time, next_run_at, active)
                VALUES (?, ?, ?, 'Basic', 5, ?, ?, ?, 1)
            """, (account_id, profile_id, quiz_topic[:200], weekday_numbers[item["day"]], item["start"], next_run))
            created_quiz_schedules += 1
        conn.execute("DELETE FROM pending_study_plan_extractions WHERE id = ?", (draft_id,))
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "id": saved_id, "source_filename": draft["source_filename"], "plan": plan,
                        "created_quiz_schedules": created_quiz_schedules})
    except Exception as exc:
        print("Confirmed study plan processing error:", exc)
        return jsonify({"error": "I couldn't build the weekly plan. Please try again. Details: " + str(exc)[:250]}), 500


@app.route("/api/uploaded-study-plan/tasks/<task_id>", methods=["PATCH"])
def uploaded_study_plan_task_api(task_id):
    if "profile_id" not in session or "account_id" not in session:
        return jsonify({"error": "Please select a profile first."}), 401
    body = request.get_json(silent=True) or {}
    completed = body.get("completed")
    if not isinstance(completed, bool):
        return jsonify({"error": "Task completion must be true or false."}), 400
    conn = get_db_connection()
    row = conn.execute("""SELECT id, plan_json FROM uploaded_study_plans
        WHERE account_id = ? AND profile_id = ? ORDER BY id DESC LIMIT 1""",
        (session["account_id"], session["profile_id"])).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "No saved weekly study plan was found."}), 404
    plan = json.loads(row["plan_json"])
    task = next((item for item in plan.get("weekly_plan", []) if item.get("id") == task_id), None)
    if not task:
        conn.close()
        return jsonify({"error": "This task is no longer in the current plan. Refresh the page and try again."}), 404
    task["completed"] = completed
    conn.execute("UPDATE uploaded_study_plans SET plan_json = ? WHERE id = ?", (json.dumps(plan, ensure_ascii=False), row["id"]))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "completed": completed})


@app.route("/api/uploaded-study-plan/tasks/<task_id>/reschedule", methods=["POST"])
def reschedule_uploaded_study_plan_task_api(task_id):
    if "profile_id" not in session or "account_id" not in session:
        return jsonify({"error": "Please select a profile first."}), 401
    conn = get_db_connection()
    row = conn.execute("""SELECT id, plan_json FROM uploaded_study_plans
        WHERE account_id = ? AND profile_id = ? ORDER BY id DESC LIMIT 1""",
        (session["account_id"], session["profile_id"])).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "No saved weekly study plan was found."}), 404
    plan = json.loads(row["plan_json"])
    entries = plan.get("weekly_plan", [])
    task = next((item for item in entries if item.get("id") == task_id), None)
    if not task:
        conn.close()
        return jsonify({"error": "This task is no longer in the current plan. Refresh the page and try again."}), 404
    if task.get("completed"):
        conn.close()
        return jsonify({"error": "A completed task does not need rescheduling."}), 400
    try:
        duration = (datetime.strptime(task["end"], "%H:%M") - datetime.strptime(task["start"], "%H:%M")).seconds // 60
    except Exception:
        duration = 30
    duration = max(15, min(duration, 240))
    day_order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    original_day_index = day_order.index(task["day"]) if task.get("day") in day_order else 0
    old_start = task.get("start", "08:00")
    others = [item for item in entries if item.get("id") != task_id]
    chosen = None
    # Try later slots on the same day first, then the following days. Slots begin on 30-minute boundaries.
    for offset in range(7):
        day = day_order[(original_day_index + offset) % 7]
        start_min = 7 * 60
        if offset == 0:
            try:
                start_min = max(start_min, (int(old_start[:2]) * 60 + int(old_start[3:])) + 30)
            except Exception:
                pass
        latest_start = 21 * 60 - duration
        candidate_min = ((start_min + 29) // 30) * 30
        while candidate_min <= latest_start:
            end_min = candidate_min + duration
            candidate = {"day": day, "start": f"{candidate_min // 60:02d}:{candidate_min % 60:02d}",
                         "end": f"{end_min // 60:02d}:{end_min % 60:02d}"}
            conflict = False
            for other in others:
                if other.get("day") != day:
                    continue
                if candidate["start"] < other.get("end", "00:00") and other.get("start", "23:59") < candidate["end"]:
                    conflict = True
                    break
            if not conflict and not (candidate["start"] == task.get("start") and candidate["end"] == task.get("end") and day == task.get("day")):
                chosen = candidate
                break
            candidate_min += 30
        if chosen:
            break
    if not chosen:
        conn.close()
        return jsonify({"error": "I couldn't find a free slot in the current plan. Please edit your timetable or try again after adding more availability."}), 409
    task.update(chosen)
    task["completed"] = False
    task["rescheduled"] = True
    plan["weekly_plan"].sort(key=lambda item: (day_order.index(item.get("day", "Monday")), item.get("start", "00:00")))
    conn.execute("UPDATE uploaded_study_plans SET plan_json = ? WHERE id = ?", (json.dumps(plan, ensure_ascii=False), row["id"]))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "new_day": chosen["day"], "start": chosen["start"], "end": chosen["end"]})


@app.route("/api/manual-quizzes", methods=["GET", "POST"])
def manual_quizzes_api():
    if "profile_id" not in session or "account_id" not in session:
        return jsonify({"error": "Please select a profile first."}), 401

    account_id, profile_id = session["account_id"], session["profile_id"]
    conn = get_db_connection()

    if request.method == "GET":
        rows = conn.execute("""
            SELECT id, topic, difficulty, question_count, scheduled_date, scheduled_time,
                   status, score, percentage, created_at, completed_at
            FROM manual_quiz_records
            WHERE account_id = ? AND profile_id = ?
            ORDER BY id DESC LIMIT 100
        """, (account_id, profile_id)).fetchall()
        conn.close()
        return jsonify([dict(row) for row in rows])

    data = request.get_json(silent=True) or {}
    topic = str(data.get("topic") or "").strip()
    difficulty = str(data.get("difficulty") or "Basic").strip()
    try:
        question_count = int(data.get("question_count", 5))
    except (TypeError, ValueError):
        conn.close()
        return jsonify({"error": "Choose a valid number of questions."}), 400

    if not topic:
        conn.close()
        return jsonify({"error": "Enter a topic for your manual quiz."}), 400
    if question_count not in (5, 10, 15, 20):
        conn.close()
        return jsonify({"error": "Choose 5, 10, 15, or 20 questions."}), 400
    if difficulty not in ("Basic", "Intermediate", "Hard I", "Hard II", "Hard III"):
        conn.close()
        return jsonify({"error": "Choose a valid difficulty level."}), 400

    scheduled_date = str(data.get("scheduled_date") or "").strip() or None
    scheduled_time = str(data.get("scheduled_time") or "").strip() or None
    if scheduled_date:
        try:
            datetime.strptime(scheduled_date, "%Y-%m-%d")
        except ValueError:
            conn.close()
            return jsonify({"error": "Choose a valid quiz date."}), 400
    if scheduled_time:
        try:
            datetime.strptime(scheduled_time, "%H:%M")
        except ValueError:
            conn.close()
            return jsonify({"error": "Choose a valid quiz time."}), 400

    conn.close()
    try:
        questions, provider = generate_quiz(topic, question_count, difficulty)
        if not questions:
            raise ValueError("No quiz questions were generated.")
    except Exception as exc:
        print("Manual quiz generation error:", exc)
        return jsonify({"error": "StudyBot couldn't generate this quiz. Please try again."}), 500

    conn = get_db_connection()
    cur = conn.execute("""
        INSERT INTO manual_quiz_records
        (account_id, profile_id, topic, difficulty, question_count, questions_json,
         scheduled_date, scheduled_time, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Generated')
    """, (account_id, profile_id, topic[:200], difficulty, len(questions),
          json.dumps(questions, ensure_ascii=False), scheduled_date, scheduled_time))
    quiz_id = cur.lastrowid
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "id": quiz_id, "topic": topic, "difficulty": difficulty,
                    "question_count": len(questions), "scheduled_date": scheduled_date,
                    "scheduled_time": scheduled_time, "provider": provider,
                    "open_url": url_for("open_manual_quiz", quiz_id=quiz_id)})


@app.route("/manual-quiz/<int:quiz_id>")
def open_manual_quiz(quiz_id):
    if "profile_id" not in session or "account_id" not in session:
        return redirect(url_for("login"))
    conn = get_db_connection()
    row = conn.execute("""SELECT * FROM manual_quiz_records
        WHERE id = ? AND account_id = ? AND profile_id = ?""",
        (quiz_id, session["account_id"], session["profile_id"])).fetchone()
    conn.close()
    if not row:
        return "Manual quiz not found.", 404
    initial_quiz = {"topic": row["topic"], "difficulty": row["difficulty"],
                    "questions": json.loads(row["questions_json"] or "[]")}
    return render_template("quiz.html", username=session.get("display_name", session.get("username", "")),
                           profile_id=session.get("profile_id"), initial_quiz=initial_quiz,
                           manual_quiz_id=quiz_id)


@app.route("/api/manual-quizzes/<int:quiz_id>/complete", methods=["POST"])
def complete_manual_quiz(quiz_id):
    if "profile_id" not in session or "account_id" not in session:
        return jsonify({"error": "Please select a profile first."}), 401
    data = request.get_json(silent=True) or {}
    try:
        score = int(data.get("score", 0))
        percentage = float(data.get("percentage", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid quiz result."}), 400
    conn = get_db_connection()
    cur = conn.execute("""UPDATE manual_quiz_records
        SET status = 'Completed', score = ?, percentage = ?, completed_at = CURRENT_TIMESTAMP
        WHERE id = ? AND account_id = ? AND profile_id = ?""",
        (score, percentage, quiz_id, session["account_id"], session["profile_id"]))
    conn.commit()
    conn.close()
    if not cur.rowcount:
        return jsonify({"error": "Manual quiz not found."}), 404
    return jsonify({"ok": True, "status": "Completed"})


@app.route("/study-plan/quiz/<path:task_id>")
def open_study_plan_quiz(task_id):
    """
    Open a quiz activity from the selected learner's saved study plan.

    Search the learner's saved plans rather than only the newest plan. This
    protects an already-rendered timetable if another plan is saved in a
    separate tab, and compares IDs as strings for consistent URL handling.
    """
    if "profile_id" not in session or "account_id" not in session:
        return redirect(url_for("login"))

    requested_task_id = str(task_id or "").strip()
    if not requested_task_id:
        return "The study-plan quiz link is missing its activity ID.", 404

    conn = get_db_connection()
    rows = conn.execute(
        """SELECT id, plan_json FROM uploaded_study_plans
           WHERE account_id = ? AND profile_id = ?
           ORDER BY id DESC""",
        (session["account_id"], session["profile_id"])
    ).fetchall()
    conn.close()

    if not rows:
        return "No saved study plan was found for this learner.", 404

    matched_task = None
    for saved_plan in rows:
        try:
            plan = json.loads(saved_plan["plan_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            continue

        for item in plan.get("weekly_plan", []):
            if not isinstance(item, dict):
                continue
            saved_task_id = str(item.get("id") or "").strip()
            if saved_task_id == requested_task_id:
                matched_task = item
                break

        if matched_task is not None:
            break

    if matched_task is None:
        app.logger.warning(
            "Study-plan quiz ID %r was not found for account=%r profile=%r",
            requested_task_id, session.get("account_id"), session.get("profile_id")
        )
        return (
            "This quiz activity could not be found in the saved study plans for "
            "the currently selected learner. Please return to My Study Plan and refresh it.",
            404
        )

    task_kind = str(matched_task.get("kind") or "").strip().lower()
    if task_kind != "quiz":
        return "This study-plan activity is not marked as a quiz.", 400

    activity = str(matched_task.get("activity") or "").strip()
    topic = re.sub(
        r"^(practice\\s+)?quiz\\s*:?\\s*",
        "",
        activity,
        flags=re.IGNORECASE
    ).strip()
    topic = topic or activity or "Study plan quiz"

    try:
        questions, provider = generate_quiz(topic, 5, "Basic")
        if not questions:
            raise ValueError("No quiz questions were generated.")

        initial_quiz = {
            "topic": topic,
            "difficulty": "Basic",
            "questions": questions,
            "provider": provider
        }
        return render_template(
            "quiz.html",
            username=session.get("display_name", session.get("username", "")),
            profile_id=session.get("profile_id"),
            initial_quiz=initial_quiz,
            manual_quiz_id=None
        )
    except Exception:
        app.logger.exception("Study-plan quiz generation failed for task %r", requested_task_id)
        return "StudyBot couldn't generate this quiz right now. Please try again.", 500


@app.route("/quiz-schedule")
def quiz_schedule_page():
    if "profile_id" not in session or "account_id" not in session:
        return redirect(url_for("login"))
    return render_template("quiz_schedule.html")


@app.route("/api/weekly-schedules", methods=["GET", "POST"])
def weekly_schedules_api():
    if "profile_id" not in session or "account_id" not in session:
        return jsonify({"error": "Please select a profile first."}), 401
    account_id, profile_id = session["account_id"], session["profile_id"]
    connection = get_db_connection()
    if request.method == "GET":
        rows = connection.execute("""
            SELECT id, topic, difficulty, question_count, weekday, run_time, next_run_at, active
            FROM weekly_quiz_schedules WHERE account_id = ? AND profile_id = ? ORDER BY active DESC, next_run_at
        """, (account_id, profile_id)).fetchall()
        connection.close()
        return jsonify([dict(row) for row in rows])
    data = request.get_json(silent=True) or {}
    topic = str(data.get("topic") or "").strip()
    difficulty = str(data.get("difficulty") or "Basic").strip()
    try:
        question_count = int(data.get("question_count", 5))
        weekday = int(data.get("weekday", 0))
        run_time = str(data.get("run_time") or "09:00")
        datetime.strptime(run_time, "%H:%M")
    except (TypeError, ValueError):
        connection.close()
        return jsonify({"error": "Choose a valid day, time, and question count."}), 400
    if not topic:
        connection.close()
        return jsonify({"error": "Enter a topic for your weekly quiz."}), 400
    if question_count not in (5, 10, 15) or weekday not in range(7):
        connection.close()
        return jsonify({"error": "Choose 5, 10, or 15 questions and a valid weekday."}), 400
    if difficulty not in ("Basic", "Intermediate", "Advanced"):
        difficulty = "Basic"
    next_run = _next_weekly_datetime(weekday, run_time).isoformat(timespec="seconds")
    cur = connection.execute("""
        INSERT INTO weekly_quiz_schedules (account_id, profile_id, topic, difficulty, question_count, weekday, run_time, next_run_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (account_id, profile_id, topic, difficulty, question_count, weekday, run_time, next_run))
    connection.commit()
    schedule_id = cur.lastrowid
    connection.close()
    return jsonify({"ok": True, "id": schedule_id, "next_run_at": next_run})


@app.route("/api/weekly-schedules/<int:schedule_id>", methods=["DELETE", "PATCH"])
def edit_weekly_schedule(schedule_id):
    if "profile_id" not in session or "account_id" not in session:
        return jsonify({"error": "Please select a profile first."}), 401
    connection = get_db_connection()
    row = connection.execute("SELECT * FROM weekly_quiz_schedules WHERE id = ? AND account_id = ? AND profile_id = ?", (schedule_id, session["account_id"], session["profile_id"])).fetchone()
    if not row:
        connection.close()
        return jsonify({"error": "Schedule not found."}), 404
    if request.method == "DELETE":
        connection.execute("UPDATE weekly_quiz_schedules SET active = 0 WHERE id = ?", (schedule_id,))
    else:
        data = request.get_json(silent=True) or {}
        active = 1 if data.get("active") else 0
        if active:
            next_run = _next_weekly_datetime(row["weekday"], row["run_time"]).isoformat(timespec="seconds")
            connection.execute("UPDATE weekly_quiz_schedules SET active = 1, next_run_at = ? WHERE id = ?", (next_run, schedule_id))
        else:
            connection.execute("UPDATE weekly_quiz_schedules SET active = 0 WHERE id = ?", (schedule_id,))
    connection.commit()
    connection.close()
    return jsonify({"ok": True})


@app.route("/api/weekly-quiz-runs")
def weekly_quiz_runs_api():
    if "profile_id" not in session or "account_id" not in session:
        return jsonify({"error": "Please select a profile first."}), 401
    connection = get_db_connection()
    rows = connection.execute("""
        SELECT id, schedule_id, topic, difficulty, question_count, status, message, scheduled_for, created_at
        FROM weekly_quiz_runs WHERE account_id = ? AND profile_id = ? ORDER BY id DESC LIMIT 50
    """, (session["account_id"], session["profile_id"])).fetchall()
    connection.close()
    return jsonify([dict(row) for row in rows])


@app.route("/api/weekly-quiz-runs/<int:run_id>")
def weekly_quiz_run_detail(run_id):
    if "profile_id" not in session or "account_id" not in session:
        return jsonify({"error": "Please select a profile first."}), 401
    connection = get_db_connection()
    row = connection.execute("""
        SELECT id, topic, difficulty, question_count, questions_json, status, message, scheduled_for
        FROM weekly_quiz_runs WHERE id = ? AND account_id = ? AND profile_id = ?
    """, (run_id, session["account_id"], session["profile_id"])).fetchone()
    connection.close()
    if not row:
        return jsonify({"error": "Scheduled quiz not found."}), 404
    result = dict(row)
    result["questions"] = json.loads(result.pop("questions_json")) if result.get("questions_json") else []
    return jsonify(result)



if __name__ == "__main__":

    scheduler_thread = threading.Thread(target=_weekly_scheduler_loop, daemon=True, name="studybot-weekly-quiz-scheduler")
    scheduler_thread.start()
    app.run(debug=True, use_reloader=False)

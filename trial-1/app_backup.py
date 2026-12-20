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
import os
import time
import uuid

from concurrent.futures import ThreadPoolExecutor

import requests
from dotenv import load_dotenv
from google import genai


app = Flask(__name__)

# Secret key for Flask login sessions
app.secret_key = "studybot-secret-key"


# --------------------------------------------------
# STUDENT ACCOUNTS
# --------------------------------------------------

STUDENTS = {

    "student1": "1234",

    "aruni": "1234",

    "test": "test"

}


# --------------------------------------------------
# LOAD ENVIRONMENT VARIABLES
# --------------------------------------------------

load_dotenv()

GEMINI_API_KEY = os.getenv(
    "GEMINI_API_KEY"
)

OPENROUTER_API_KEY = os.getenv(
    "OPENROUTER_API_KEY"
)


# --------------------------------------------------
# GEMINI CLIENT
# --------------------------------------------------

gemini_client = None

if GEMINI_API_KEY:

    gemini_client = genai.Client(
        api_key=GEMINI_API_KEY
    )


# --------------------------------------------------
# MODELS
# --------------------------------------------------

GEMINI_MODEL = "gemini-3.8-flash"

OPENROUTER_MODEL = "openrouter/free"


# --------------------------------------------------
# BACKGROUND AI JOBS
# --------------------------------------------------

executor = ThreadPoolExecutor(
    max_workers=3
)

ai_jobs = {}


# --------------------------------------------------
# STUDYBOT SYSTEM PROMPT
# --------------------------------------------------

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


# --------------------------------------------------
# QUIZ SYSTEM PROMPT
# --------------------------------------------------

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


# --------------------------------------------------
# ERROR DETECTION
# --------------------------------------------------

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


# --------------------------------------------------
# PARSE AI CHAT RESPONSE
# --------------------------------------------------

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


# --------------------------------------------------
# PARSE QUIZ RESPONSE
# --------------------------------------------------

def parse_quiz_response(response_text):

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

        questions = data.get(
            "questions",
            []
        )

        if not isinstance(
            questions,
            list
        ):

            raise ValueError(
                "Questions must be a list."
            )

        cleaned_questions = []

        for question in questions:

            if not isinstance(
                question,
                dict
            ):

                continue

            question_text = (
                question.get(
                    "question",
                    ""
                )
                .strip()
            )

            options = question.get(
                "options",
                []
            )

            answer = question.get(
                "answer"
            )

            explanation = (
                question.get(
                    "explanation",
                    ""
                )
                .strip()
            )

            if not question_text:

                continue

            if (
                not isinstance(
                    options,
                    list
                )
                or len(options) != 4
            ):

                continue

            if not all(
                isinstance(
                    option,
                    str
                )
                and option.strip()
                for option in options
            ):

                continue

            if not isinstance(
                answer,
                int
            ):

                continue

            if answer not in [
                0,
                1,
                2,
                3
            ]:

                continue

            cleaned_questions.append({

                "question":
                    question_text,

                "options":
                    [
                        option.strip()
                        for option in options
                    ],

                "answer":
                    answer,

                "explanation":
                    explanation

            })

        if not cleaned_questions:

            raise ValueError(
                "No valid quiz questions were generated."
            )

        return cleaned_questions

    except Exception as error:

        print(
            "Quiz parsing error:",
            error
        )

        raise ValueError(
            "The AI returned an invalid quiz format."
        )


# --------------------------------------------------
# PREPARE CONVERSATION HISTORY
# --------------------------------------------------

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


# --------------------------------------------------
# BUILD GEMINI CHAT PROMPT
# --------------------------------------------------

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


# --------------------------------------------------
# ASK GEMINI - CHAT
# --------------------------------------------------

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


# --------------------------------------------------
# ASK OPENROUTER - CHAT
# --------------------------------------------------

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


# --------------------------------------------------
# GENERATE AI CHAT REPLY
# --------------------------------------------------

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


# --------------------------------------------------
# BUILD QUIZ PROMPT
# --------------------------------------------------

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


# --------------------------------------------------
# ASK GEMINI - QUIZ
# --------------------------------------------------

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


# --------------------------------------------------
# ASK OPENROUTER - QUIZ
# --------------------------------------------------

def ask_openrouter_quiz(
    topic,
    question_count,
    difficulty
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

    prompt = build_quiz_prompt(
        topic,
        question_count,
        difficulty
    )

    messages = [

        {
            "role":
                "system",

            "content":
                QUIZ_SYSTEM_PROMPT

        },

        {
            "role":
                "user",

            "content":
                prompt

        }

    ]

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
        "OpenRouter quiz generation succeeded."
    )

    return parse_quiz_response(
        ai_text
    )


# --------------------------------------------------
# GENERATE QUIZ
# GEMINI → OPENROUTER FALLBACK
# --------------------------------------------------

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


# --------------------------------------------------
# BACKGROUND AI JOB
# --------------------------------------------------

def run_ai_job(
    job_id,
    message,
    history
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

        ai_jobs[job_id] = {

            "status":
                "completed",

            "reply":
                reply,

            "emotion":
                emotion,

            "provider":
                provider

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
                "None"

        }


# --------------------------------------------------
# LOGIN PAGE
# --------------------------------------------------

@app.route(
    "/login",
    methods=["GET", "POST"]
)
def login():

    if request.method == "POST":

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

        if (
            username in STUDENTS
            and STUDENTS[username] == password
        ):

            session["username"] = username

            return redirect(
                url_for("home")
            )

        return render_template(
            "login.html",
            error="Incorrect username or password."
        )

    return render_template(
        "login.html"
    )

# --------------------------------------------------
# REGISTER PAGE
# --------------------------------------------------

@app.route(
    "/register",
    methods=["GET", "POST"]
)
def register():

    if request.method == "POST":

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


        # ------------------------------------------
        # CHECK USERNAME
        # ------------------------------------------

        if not username:

            return render_template(
                "register.html",
                error="Please enter a username."
            )


        # ------------------------------------------
        # CHECK IF USERNAME ALREADY EXISTS
        # ------------------------------------------

        if username in STUDENTS:

            return render_template(
                "register.html",
                error="That username already exists. Please choose another one."
            )


        # ------------------------------------------
        # CHECK PASSWORD
        # ------------------------------------------

        if not password:

            return render_template(
                "register.html",
                error="Please enter a password."
            )


        # ------------------------------------------
        # CHECK PASSWORD MATCH
        # ------------------------------------------

        if password != confirm_password:

            return render_template(
                "register.html",
                error="The passwords do not match."
            )


        # ------------------------------------------
        # CREATE ACCOUNT
        # ------------------------------------------

        STUDENTS[username] = password


        print(
            f"New StudyBot account created: {username}"
        )


        # ------------------------------------------
        # SEND USER TO LOGIN
        # ------------------------------------------

        return redirect(
            url_for("login")
        )


    return render_template(
        "register.html"
    )
# --------------------------------------------------
# LOGOUT
# --------------------------------------------------

@app.route("/logout")
def logout():

    session.pop(
        "username",
        None
    )

    return redirect(
        url_for("login")
    )


# --------------------------------------------------
# HOME PAGE
# --------------------------------------------------

@app.route("/")
def home():

    if "username" not in session:

        return redirect(
            url_for("login")
        )

    return render_template(
    "index.html",
    username=session["username"],
    profile_id=session["profile_id"]
)


# --------------------------------------------------
# WEEK REPORT PAGE
# --------------------------------------------------

@app.route("/week-report")
def week_report():

    if "username" not in session:

        return redirect(
            url_for("login")
        )

    return render_template(
        "week-report.html",
        username=session["username"]
    )


# --------------------------------------------------
# QUIZ PAGE
# --------------------------------------------------

@app.route("/quiz")
def quiz():

    if "username" not in session:

        return redirect(
            url_for("login")
        )

    return render_template(
        "quiz.html",
        username=session["username"]
    )


# --------------------------------------------------
# GENERATE QUIZ API
# --------------------------------------------------

@app.route(
    "/generate-quiz",
    methods=["POST"]
)
def generate_quiz_route():

    # Make sure the student is logged in

    if "username" not in session:

        return jsonify({

            "error":
                "Please log in first."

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


# --------------------------------------------------
# CHAT API
# START BACKGROUND JOB
# --------------------------------------------------

@app.route(
    "/chat",
    methods=["POST"]
)
def chat():

    # Make sure the student is logged in

    if "username" not in session:

        return jsonify({

            "error":
                "Please log in first."

        }), 401

    data = request.get_json(
        silent=True
    ) or {}

    message = (
        data.get("message") or ""
    ).strip()


    # Get conversation history

    history = prepare_history(
        data.get(
            "history",
            []
        )
    )


    # Check message

    if not message:

        return jsonify({

            "error":
                "Please enter a question first."

        }), 400


    # CREATE UNIQUE JOB ID

    job_id = str(
        uuid.uuid4()
    )


    # SAVE INITIAL JOB STATUS

    ai_jobs[job_id] = {

        "status":
            "processing"

    }


    # START AI IN BACKGROUND

    executor.submit(

        run_ai_job,

        job_id,

        message,

        history

    )


    print(
        f"Background AI job created: {job_id}"
    )


    # RETURN JOB ID IMMEDIATELY

    return jsonify({

        "job_id":
            job_id,

        "status":
            "processing"

    })


# --------------------------------------------------
# CHECK AI JOB STATUS
# --------------------------------------------------

@app.route(
    "/chat-status/<job_id>",
    methods=["GET"]
)
def chat_status(
    job_id
):

    # Make sure the student is logged in

    if "username" not in session:

        return jsonify({

            "error":
                "Please log in first."

        }), 401

    job = ai_jobs.get(
        job_id
    )


    # Job doesn't exist

    if job is None:

        return jsonify({

            "status":
                "not_found"

        }), 404


    # Job still processing

    if job["status"] == "processing":

        return jsonify({

            "status":
                "processing"

        })


    # Job completed or failed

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


# --------------------------------------------------
# RUN FLASK
# --------------------------------------------------

if __name__ == "__main__":

    app.run(
        debug=True
    )
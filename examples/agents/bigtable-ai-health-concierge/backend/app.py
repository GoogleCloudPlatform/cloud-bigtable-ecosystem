import argparse
import asyncio
import os
import re
import uuid

# Allow insecure transport for local development (Google OAuth requires this for HTTP)
os.environ['OAUTHLIB_INSECURE_TRANSPORT'] = '1'

# Optimize gRPC concurrency and polling for local single-threaded Execution
os.environ['GRPC_ENABLE_FORK_SUPPORT'] = '1'
os.environ['GRPC_VERBOSITY'] = 'ERROR'

# Explicitly disable mTLS certificate discovery and exponential tenacity retry loops
os.environ['GOOGLE_API_USE_CLIENT_CERTIFICATE'] = 'false'
os.environ['GOOGLE_API_USE_MTLS_ENDPOINT'] = 'never'
os.environ.setdefault('OTEL_SDK_DISABLED', 'true')

from flask import Flask, jsonify, request, session, redirect
from flask_cors import CORS
from auth import authenticate_user, callback_handler
from agentscaffold import chat_with_agent
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), '../.env'))

app = Flask(__name__)
flask_secret_key = os.getenv("FLASK_SECRET_KEY", "").strip()
if not flask_secret_key:
    raise RuntimeError(
        "FLASK_SECRET_KEY environment variable must be set and non-empty. "
        "Generate one with: "
        'python3 -c "import secrets; print(secrets.token_hex(32))"'
    )
app.secret_key = flask_secret_key
CORS(
    app,
    supports_credentials=True,
    origins=[re.compile(r"^http://(localhost|127\.0\.0\.1)(:\d+)?$")],
)

# Optional identity parameter (can be set via --user CLI flag or DEMO_PATIENT_EMAIL in .env)
DEMO_PATIENT_EMAIL = os.getenv("DEMO_PATIENT_EMAIL", "").strip() or None


def _format_display_name(email: str) -> str:
    return email.split('@')[0].replace('.', ' ').title()


def _is_demo_bypass_enabled() -> bool:
    """Allows request-level demo identity overrides only in debug mode or when explicitly enabled."""
    return bool(app.debug or os.getenv("ALLOW_DEMO_BYPASS", "").strip().lower() == "true")


def _apply_demo_user_session(user_email: str) -> tuple[str, str]:
    """Stores a demo user identity in the session and returns (name, email)."""
    session.pop('force_login', None)
    session['email'] = user_email
    session['name'] = _format_display_name(user_email)
    return session['name'], session['email']


def _resolve_identity():
    """Returns (name, email) from ?user= query param (when bypass enabled), active session, or CLI parameter."""
    if _is_demo_bypass_enabled():
        user_param = request.args.get('user', '').strip()
        if user_param:
            return _apply_demo_user_session(user_param)

    if 'email' in session and session['email']:
        return session.get('name', _format_display_name(session['email'])), session['email']

    if DEMO_PATIENT_EMAIL and not session.get('force_login'):
        return _format_display_name(DEMO_PATIENT_EMAIL), DEMO_PATIENT_EMAIL

    return None, None


@app.route('/auth/login')
def login():
    frontend_host = request.host.split(':')[0] if request.host else '127.0.0.1'
    if frontend_host not in ('localhost', '127.0.0.1'):
        frontend_host = '127.0.0.1'
    if _is_demo_bypass_enabled():
        user_param = request.args.get('user', '').strip()
        if user_param:
            _apply_demo_user_session(user_param)
            return redirect(f"http://{frontend_host}:3000/chat")

    if DEMO_PATIENT_EMAIL and not session.get('force_login'):
        return redirect(f"http://{frontend_host}:3000/chat")

    session.pop('force_login', None)
    return redirect(authenticate_user())


@app.route('/auth/callback')
def callback():
    return callback_handler()


@app.route('/api/user')
def get_user():
    name, email = _resolve_identity()
    if email:
        return jsonify({
            "name": name,
            "email": email
        })
    return jsonify({"error": "Unauthorized"}), 401


@app.route('/api/chat', methods=['POST'])
def chat():
    _, user_email = _resolve_identity()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    if not user_email and _is_demo_bypass_enabled():
        user_val = data.get("user")
        if isinstance(user_val, str) and user_val.strip():
            _, user_email = _apply_demo_user_session(user_val.strip())

    if not user_email:
        return jsonify({"error": "Unauthorized"}), 401

    message = data.get("message")
    if not message or not isinstance(message, str) or not message.strip():
        return jsonify({"error": "Bad Request: 'message' is required and must be a non-empty string"}), 400
    access_token = session.get('access_token')
    refresh_token = session.get('refresh_token')

    if 'chat_session_id' not in session:
        session['chat_session_id'] = str(uuid.uuid4())
    session_id = session['chat_session_id']

    response = asyncio.run(chat_with_agent(user_email, message, access_token, refresh_token, session_id=session_id))
    return jsonify({"response": response})


@app.route('/api/logout')
def logout():
    session.clear()
    session['force_login'] = True
    return jsonify({"success": True})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Run the Personal Health Concierge backend.")
    parser.add_argument(
        "--user",
        dest="demo_user",
        default=None,
        help="Optional patient email (e.g. john.doe@gmail.com) to skip Google OAuth login.",
    )
    args = parser.parse_args()
    if args.demo_user:
        DEMO_PATIENT_EMAIL = args.demo_user.strip()

    app.run(port=5000, debug=True, threaded=False, use_reloader=False)
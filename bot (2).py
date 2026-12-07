#!/usr/bin/env python3
"""Authorized single-project Firebase Client ID updater via Telegram.

The Firebase URL is entered at runtime in Telegram; it is not hardcoded.
The bot only allows configured Telegram admins and requires preview + confirm.
It updates only the configured Client ID field under the configured device path.
It never sends SMS or edits SMS/original device fields.
"""

import hashlib
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import firebase_admin
from firebase_admin import credentials, db
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

LOG = logging.getLogger("firebase-clientid-runtime-bot")
ASK_URL, ASK_CLIENT_ID = range(2)


def required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def admin_ids() -> set[int]:
    raw = required("TELEGRAM_ADMIN_IDS")
    return {int(x.strip()) for x in raw.split(",") if x.strip()}


BOT_TOKEN = required("TELEGRAM_BOT_TOKEN")
ADMIN_IDS = admin_ids()
SERVICE_ACCOUNT_JSON = required("FIREBASE_SERVICE_ACCOUNT_JSON")
DEVICE_PATH = os.getenv("FIREBASE_DEVICE_PATH", "clients").strip("/")
CLIENT_ID_FIELD = os.getenv("FIREBASE_CLIENT_ID_FIELD", "clientId").strip()
MAX_PREVIEW = int(os.getenv("MAX_PREVIEW", "100"))
CONFIRM_TTL = int(os.getenv("CONFIRM_TTL_SECONDS", "300"))

if not DEVICE_PATH or not CLIENT_ID_FIELD:
    raise RuntimeError("FIREBASE_DEVICE_PATH and FIREBASE_CLIENT_ID_FIELD are required")


@dataclass
class Pending:
    app_name: str
    firebase_url: str
    client_id: str
    device_keys: list[str]
    expires_at: float


def authorized(update: Update) -> bool:
    user = update.effective_user
    return bool(user and user.id in ADMIN_IDS)


def valid_firebase_url(value: str) -> bool:
    try:
        u = urlparse(value.strip().rstrip("/"))
        host = (u.hostname or "").lower()
        return u.scheme == "https" and (
            host.endswith(".firebaseio.com") or host.endswith(".firebasedatabase.app")
        )
    except Exception:
        return False


def app_for(url: str):
    """Use the configured service account against the runtime-provided URL."""
    clean = url.strip().rstrip("/")
    name = "runtime_" + hashlib.sha256(clean.lower().encode()).hexdigest()[:24]
    try:
        return firebase_admin.get_app(name), name
    except ValueError:
        app = firebase_admin.initialize_app(
            credentials.Certificate(SERVICE_ACCOUNT_JSON),
            {"databaseURL": clean},
            name=name,
        )
        return app, name


def read_devices(app) -> dict[str, Any]:
    value = db.reference(DEVICE_PATH, app=app).get()
    if not isinstance(value, dict):
        raise RuntimeError(f"'{DEVICE_PATH}' is not a device object/map")
    return value


def device_keys(value: dict[str, Any]) -> list[str]:
    return [k for k, v in value.items() if isinstance(v, dict)]


def mask(value: str) -> str:
    return value if len(value) <= 4 else "*" * (len(value) - 4) + value[-4:]


def main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Firebase", callback_data="firebase_start")]])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update):
        await update.message.reply_text("Unauthorized admin account.")
        return
    await update.message.reply_text(
        "Firebase Client ID updater\nPress Firebase to enter the project URL.",
        reply_markup=main_keyboard(),
    )


async def firebase_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not authorized(update):
        await query.edit_message_text("Unauthorized admin account.")
        return ConversationHandler.END
    context.user_data.pop("pending", None)
    await query.edit_message_text(
        "Send the authorized Firebase Realtime Database URL.\n"
        "Example: https://your-project-default-rtdb.firebaseio.com\n\n"
        "No Firebase URL is stored in the source code."
    )
    return ASK_URL


async def receive_url(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not authorized(update):
        await update.message.reply_text("Unauthorized admin account.")
        return ConversationHandler.END
    url = update.message.text.strip().rstrip("/")
    if not valid_firebase_url(url):
        await update.message.reply_text(
            "Invalid Firebase Realtime Database URL. Use an HTTPS URL ending in "
            ".firebaseio.com or .firebasedatabase.app. Send it again."
        )
        return ASK_URL
    context.user_data["firebase_url"] = url
    await update.message.reply_text(
        f"Firebase URL received:\n{url}\n\nNow send the new Client ID."
    )
    return ASK_CLIENT_ID


async def receive_client_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not authorized(update):
        await update.message.reply_text("Unauthorized admin account.")
        return ConversationHandler.END
    client_id = update.message.text.strip()
    if not client_id or len(client_id) > 200 or "\n" in client_id:
        await update.message.reply_text("Client ID must be 1–200 characters on one line. Send it again.")
        return ASK_CLIENT_ID
    url = context.user_data.get("firebase_url")
    if not url:
        await update.message.reply_text("Session expired. Press Firebase and start again.", reply_markup=main_keyboard())
        return ConversationHandler.END
    try:
        app, app_name = app_for(url)
        devices = read_devices(app)
        keys = device_keys(devices)
        if not keys:
            await update.message.reply_text("No device records found. No changes made.", reply_markup=main_keyboard())
            return ConversationHandler.END
        context.user_data["pending"] = Pending(
            app_name=app_name,
            firebase_url=url,
            client_id=client_id,
            device_keys=keys,
            expires_at=time.time() + CONFIRM_TTL,
        )
        preview = "\n".join(f"- {k}" for k in keys[:MAX_PREVIEW])
        if len(keys) > MAX_PREVIEW:
            preview += f"\n- … and {len(keys) - MAX_PREVIEW} more"
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("Confirm update", callback_data="apply_clientid"),
             InlineKeyboardButton("Cancel", callback_data="cancel_clientid")]
        ])
        await update.message.reply_text(
            "DRY-RUN PREVIEW — nothing changed\n\n"
            f"Firebase: {url}\n"
            f"Device path: {DEVICE_PATH}\n"
            f"Field: {CLIENT_ID_FIELD}\n"
            f"New Client ID: {mask(client_id)}\n"
            f"Devices to update: {len(keys)}\n\n"
            f"Device IDs:\n{preview}\n\n"
            "Only the configured Client ID field will be written; SMS and other fields are untouched.",
            reply_markup=keyboard,
        )
    except Exception as exc:
        LOG.exception("preview failed")
        await update.message.reply_text(f"Read/preview failed; no changes made: {exc}", reply_markup=main_keyboard())
    return ConversationHandler.END


async def apply_client_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    if not authorized(update):
        await query.edit_message_text("Unauthorized admin account.")
        return
    item: Pending | None = context.user_data.get("pending")
    if not item or time.time() > item.expires_at:
        context.user_data.pop("pending", None)
        await query.edit_message_text("Preview expired. Press Firebase and start again.", reply_markup=main_keyboard())
        return
    try:
        app = firebase_admin.get_app(item.app_name)
        current = read_devices(app)
        current_keys = device_keys(current)
        if current_keys != item.device_keys:
            context.user_data.pop("pending", None)
            await query.edit_message_text("Device list changed since preview. No changes made.", reply_markup=main_keyboard())
            return
        updates = {
            f"{DEVICE_PATH}/{key}/{CLIENT_ID_FIELD}": item.client_id
            for key in item.device_keys
        }
        await db.reference("/", app=app).update(updates)
        # Verify the exact field for every updated device.
        verify = read_devices(app)
        failed = [k for k in item.device_keys if not isinstance(verify.get(k), dict) or verify[k].get(CLIENT_ID_FIELD) != item.client_id]
        context.user_data.pop("pending", None)
        if failed:
            await query.edit_message_text(
                f"Write completed but verification failed for {len(failed)} device(s). No rollback was attempted.",
                reply_markup=main_keyboard(),
            )
        else:
            await query.edit_message_text(
                f"Verified successfully: {len(updates)} device(s) updated.\n"
                f"Firebase: {item.firebase_url}\n"
                f"Only field changed: {CLIENT_ID_FIELD}",
                reply_markup=main_keyboard(),
            )
    except Exception as exc:
        LOG.exception("apply failed")
        context.user_data.pop("pending", None)
        await query.edit_message_text(f"Update failed; verify Firebase before retrying: {exc}", reply_markup=main_keyboard())


async def cancel_client_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    if not authorized(update):
        await query.edit_message_text("Unauthorized admin account.")
        return
    context.user_data.pop("pending", None)
    await query.edit_message_text("Cancelled. No Firebase changes made.", reply_markup=main_keyboard())


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if authorized(update):
        context.user_data.clear()
        await update.message.reply_text("Cancelled. No Firebase changes made.", reply_markup=main_keyboard())


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    application = Application.builder().token(BOT_TOKEN).build()
    conversation = ConversationHandler(
        entry_points=[CallbackQueryHandler(firebase_button, pattern="^firebase_start$")],
        states={
            ASK_URL: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_url)],
            ASK_CLIENT_ID: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_client_id)],
        },
        fallbacks=[CommandHandler("cancel", cancel_command)],
        per_user=True,
        per_chat=True,
    )
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("cancel", cancel_command))
    application.add_handler(conversation)
    application.add_handler(CallbackQueryHandler(apply_client_id, pattern="^apply_clientid$"))
    application.add_handler(CallbackQueryHandler(cancel_client_id, pattern="^cancel_clientid$"))
    LOG.info("Runtime Firebase Client ID bot started")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()

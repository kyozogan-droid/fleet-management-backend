"""SMS / WhatsApp delivery hook. Replace the body with your provider (Africa's Talking, Twilio, WhatsApp Cloud API...)."""
import logging

logger = logging.getLogger(__name__)


def send_sms(phone: str, text: str) -> None:
    logger.info("SMS to %s: %s", phone, text)

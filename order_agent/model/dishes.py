"""Dish words common on Pakistani restaurant calls (spec 013): Deepgram's key terms besides a call's own names."""

# Dishes a Pakistani restaurant may name on a call whether or not they are in the brief or menu: Deepgram's key terms
# besides the hint (Saif's Linphone call 2026-12-18 heard "chicken pickup" for tikka and "chicken thigh" for karahi).
# Not added to local Whisper's prompt, which works best with the call's own names only.
COMMON_DISHES: tuple[str, ...] = (
    "karahi", "chicken karahi", "mutton karahi", "tikka", "chicken tikka", "boti", "seekh kabab", "chapli kabab",
    "biryani", "pulao", "raita", "naan", "roti", "paratha", "daal", "haleem", "nihari", "korma", "qorma", "handi",
    "jalfrezi", "sajji", "tandoori", "pakora", "samosa", "lassi", "kheer", "gulab jamun", "zarda",
)

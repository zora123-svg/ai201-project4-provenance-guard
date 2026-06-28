"""Confidence scoring and transparency label generation."""

LLM_WEIGHT = 0.60
STYLO_WEIGHT = 0.40
SHORT_TEXT_THRESHOLD = 50  # words

AI_THRESHOLD = 0.70
HUMAN_THRESHOLD = 0.35


def compute_confidence(llm_score: float, stylo_score: float, word_count: int) -> tuple[float, bool]:
    """
    Combine LLM and stylometric signals into a single confidence score.

    On short texts (<50 words) the stylometric signal is unreliable, so its
    weight is reduced to 20 % and the LLM gets 80 %.

    Returns (confidence: float, low_data_warning: bool).
    """
    if word_count < SHORT_TEXT_THRESHOLD:
        lw, sw = 0.80, 0.20
        low_data = True
    else:
        lw, sw = LLM_WEIGHT, STYLO_WEIGHT
        low_data = False

    confidence = round(lw * llm_score + sw * stylo_score, 4)
    return confidence, low_data


def generate_label(confidence: float) -> tuple[str, str]:
    """
    Map a confidence score to a (variant_name, label_text) pair.

    Thresholds:
      ≥ 0.70  → high_confidence_ai
      ≤ 0.35  → high_confidence_human
      else    → uncertain

    The asymmetric thresholds are intentional: false positives (labelling a
    human's work as AI) are more harmful on a creative platform than false
    negatives, so the AI label requires stronger evidence.
    """
    pct = round(confidence * 100)
    human_pct = 100 - pct

    if confidence >= AI_THRESHOLD:
        variant = "high_confidence_ai"
        text = (
            f"⚠️ AI-Generated Content — Our analysis found strong indicators that "
            f"this submission was produced by an AI writing tool (confidence: {pct}%). "
            f"If you are the author and believe this is incorrect, you can submit an appeal."
        )
    elif confidence <= HUMAN_THRESHOLD:
        variant = "high_confidence_human"
        text = (
            f"✅ Human-Written — Our analysis found strong indicators that this content "
            f"was written by a person (confidence: {human_pct}% human). "
            f"Attribution scores are not perfect; creators may always appeal."
        )
    else:
        variant = "uncertain"
        text = (
            "🔍 Attribution Unclear — Our system was unable to determine with confidence "
            "whether this content is human- or AI-written. It will be displayed without "
            "a definitive label. Creators may submit an appeal to provide additional context."
        )

    return variant, text


def attribution_from_confidence(confidence: float) -> str:
    if confidence >= AI_THRESHOLD:
        return "likely_ai"
    if confidence <= HUMAN_THRESHOLD:
        return "likely_human"
    return "uncertain"

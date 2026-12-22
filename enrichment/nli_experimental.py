"""Offline semantic reviewer prototype, not active in the production pipeline."""

MODEL_ID = "cross-encoder/nli-deberta-v3-small"
LABELS = {"entailment", "contradiction", "neutral"}


class NLIReview:
    def __init__(self, model_id=MODEL_ID):
        try:
            from sentence_transformers import CrossEncoder
        except ImportError as exc:
            raise RuntimeError("Install requirements-nli.txt to use experimental NLI") from exc
        self.model = CrossEncoder(model_id, device="cpu", trust_remote_code=False)
        self.labels = {int(i): str(label).lower() for i, label in self.model.model.config.id2label.items()}
        if set(self.labels.values()) != LABELS:
            raise ValueError(f"Unexpected NLI labels: {self.labels}")

    def predict(self, pairs):
        if not pairs:
            return []
        scores = self.model.predict(pairs, apply_softmax=True, batch_size=8, show_progress_bar=False)
        return [{self.labels[i]: float(s) for i, s in enumerate(row)} for row in scores]

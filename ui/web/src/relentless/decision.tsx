import { useState } from "react";
import { Button } from "@/components/ui/button-clean";
import { ApiError, decideIssue, isUnauthorized } from "./api.ts";
import { t } from "./strings.ts";

type Props = {
  number: number;
  csrfToken: string;
  disabled: boolean;
  onUnauthorized: () => void;
  onRefresh: () => void;
};

export function Decision({ number, csrfToken, disabled, onUnauthorized, onRefresh }: Props) {
  const [step, setStep] = useState<"ready" | "saving" | "done" | "error" | "conflict">("ready");
  const save = async () => {
    if (disabled || step === "saving" || step === "done") return;
    setStep("saving");
    try {
      await decideIssue(number, csrfToken);
      setStep("done");
    } catch (err) {
      if (isUnauthorized(err)) return onUnauthorized();
      setStep(err instanceof ApiError && err.status === 409 ? "conflict" : "error");
    }
    onRefresh();
  };
  if (step === "done") return <p role="status" className="rl-reply__ok">{t.decisionOk}</p>;
  return (
    <div className="rl-decision">
      {(step === "error" || step === "conflict") &&
        <span role="alert">{step === "conflict" ? t.decisionConflict : t.decisionError}</span>}
      <Button size="sm" loading={step === "saving"} disabled={disabled || step === "saving"} onClick={save}>
        {t.decide}
      </Button>
    </div>
  );
}

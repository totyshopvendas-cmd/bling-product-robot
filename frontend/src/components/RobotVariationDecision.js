const labels = {
  ready: "Variações aprovadas pelo detector", applied: "Variações criadas", preserved: "Cadastro preservado",
  preview: "Somente análise", no_variations: "Sem variações escolhíveis", review: "Revisão necessária", error: "Não concluído",
};

export const RobotVariationDecision = ({ plan, testId }) => {
  if (!plan) return null;
  const warning = ["review", "error"].includes(plan.status);
  return (
    <details className="mt-3 min-w-0 border-t border-border pt-3 text-xs" data-testid={testId}>
      <summary className={`cursor-pointer font-semibold transition-colors hover:text-[#EE7B22] ${warning ? "text-amber-800" : "text-zinc-700"}`}
        data-testid={`${testId}-toggle`}>
        {labels[plan.status] || plan.status}
      </summary>
      <p className="mt-2 break-words text-muted-foreground" data-testid={`${testId}-reason`}>{plan.reason}</p>
      {plan.stock_errors?.map((error, index) => <p key={index} className="mt-1 text-amber-800 break-words" data-testid={`${testId}-stock-error-${index}`}>{error}</p>)}
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        {(plan.analysis?.axes || []).map((axis) => (
          <div className="min-w-0" key={axis.axis} data-testid={`${testId}-${axis.axis}`}>
            <div className="font-semibold">{axis.axis} · {axis.blocked ? "Bloqueado" : axis.should_create ? "Escolhível" : "Não criar"}</div>
            <p className="mt-1 break-words text-muted-foreground">{axis.decision_reason}</p>
            {axis.options?.map((option, index) => (
              <div className="mt-1 break-words" key={option.value} data-testid={`${testId}-${axis.axis}-option-${index}`}>
                {option.value} · {option.stock === null ? "Quantidade não informada" : option.stock === 0 ? "Esgotado · 0 un" : `${option.stock} un`}
              </div>
            ))}
          </div>
        ))}
      </div>
    </details>
  );
};
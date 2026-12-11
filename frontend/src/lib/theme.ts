// One colour per entity type, shared by graph, chips and legends.
export const TYPE_COLORS: Record<string, string> = {
  Person: "#ff8fab", Company: "#8b7cff", Product: "#5ab0ff", Patent: "#ffb547", Publication: "#3dd6c6",
  Book: "#3dd6c6", Interview: "#c38bff", Event: "#5ab0ff", Award: "#ffd166", Institution: "#7bd88f",
  Idea: "#f78c6b", Skill: "#a3b1c6",
};
export const typeColor = (t: string) => TYPE_COLORS[t] ?? "#a3b1c6";

export const STATUS_LABEL: Record<string, string> = {
  unverified: "Unverified", verified: "Verified", disputed: "Disputed", rejected: "Rejected", corrected: "Corrected",
};

export const KIND_LABEL: Record<string, string> = {
  documented_fact: "Documented fact", reported_claim: "Reported claim", source_excerpt: "Source excerpt",
  ai_interpretation: "AI interpretation",
  prediction: "Prediction", notice: "Note",
};

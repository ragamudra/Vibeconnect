// One colour per entity type, shared by graph, chips and legends.
export const TYPE_COLORS: Record<string, string> = {
  Person: "#ff8fab", Role: "#cdb4ff", Product: "#5ab0ff", Patent: "#ffb547", Publication: "#3dd6c6",
  Book: "#3dd6c6", Interview: "#c38bff", Event: "#5ab0ff", Award: "#ffd166", Topic: "#f78c6b",
  View: "#ff6b6b", Skill: "#a3b1c6",
  // Organization subclasses (ontology v1)
  Company: "#8b7cff", EducationalInstitution: "#7bd88f", NonProfit: "#4fd1a5", Association: "#9ad0ff",
  MediaOrganization: "#e58bff", Publisher: "#2bb3a3", GovernmentBody: "#b0c4de", ResearchLab: "#6fa8ff",
  // pre-v1 names, in case an old graph is shown before conversion
  Institution: "#7bd88f", Idea: "#f78c6b",
};
export const typeColor = (t: string) => TYPE_COLORS[t] ?? "#a3b1c6";

export const STATUS_LABEL: Record<string, string> = {
  unverified: "Unverified", verified: "Verified", disputed: "Disputed", rejected: "Rejected", corrected: "Corrected",
};

export const KIND_LABEL: Record<string, string> = {
  documented_fact: "Documented fact", reported_claim: "Reported claim", source_excerpt: "Source excerpt",
  ai_interpretation: "AI interpretation",
  prediction: "Prediction", simulated_argument: "Simulated argument", notice: "Note",
};

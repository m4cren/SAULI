"use client";
import { useKiosk } from "../_hooks/useKioskFlow";
import StorageGuidance from "./StorageGuidance";

export default function PlacementScreen() {
  const { state } = useKiosk();
  const assignment = state.assignment;
  if (!assignment) return <p role="alert">Please ask SAULI staff for help locating your compartment.</p>;
  const section = assignment.section === "medium" || assignment.section === "Medium-size" ? "Medium-size" : "Pocket-size";
  return <StorageGuidance kind="deposit" slot={assignment.slot_code} section={section} />;
}

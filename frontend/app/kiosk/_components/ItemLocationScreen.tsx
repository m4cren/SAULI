"use client";
import { isSlotCode } from "@/libs/storage/slots";
import { useKiosk } from "../_hooks/useKioskFlow";
import FlowHeading from "./FlowHeading";
import StorageGuidance from "./StorageGuidance";

export default function ItemLocationScreen() {
  const { state } = useKiosk();
  const retrieval = state.validatedRetrieval;
  if (!retrieval) return null;
  if (!isSlotCode(retrieval.slot_code)) return <FlowHeading flow="retrieve" current={2} title="Staff assistance needed" subtitle="Please ask staff to locate this item." />;
  return <StorageGuidance kind="retrieval" slot={retrieval.slot_code} section={retrieval.section === "pocket" ? "Pocket-size" : "Medium-size"} item={retrieval.item_summary} />;
}

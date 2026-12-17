import type { SlotAvailability } from "@/libs/api/sauli";

export function homeCapacity(
  availability: Partial<Record<"pocket" | "medium", SlotAvailability>>,
  error: boolean,
): "checking" | "available" | "full" | "unavailable" {
  if (error) return "unavailable";
  if (!availability.pocket || !availability.medium) return "checking";
  return availability.pocket.can_assign || availability.medium.can_assign ? "available" : "full";
}

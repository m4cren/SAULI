import SearchPromptForm from "@/app/(claimant)/_components/SearchPromptForm";
import SearchTip from "@/app/(claimant)/_components/SearchTip";
import MissingReportsShortcut from "@/app/(claimant)/_components/MissingReportsShortcut";
import ClientHero from "@/app/components/ClientHero";

export default function ClaimantHome() {
  return <>
    <ClientHero title="What did you lose?" subtitle="Describe what you remember and SAULI will search for possible matches." />
    <main className="client-content client-overlap">
      <SearchPromptForm />
      <MissingReportsShortcut />
      <SearchTip />
    </main>
  </>;
}

import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Data Deletion Instructions | SAULI",
  description: "How to request deletion of SAULI account and Facebook Login data.",
};

export default function DataDeletionPage() {
  return (
    <main className="min-h-screen bg-[#f5faf9] px-5 py-12 text-[#12323a] sm:py-16">
      <article className="mx-auto max-w-3xl rounded-2xl border border-[#d6e8e5] bg-white px-6 py-10 shadow-sm sm:px-10">
        <a href="/" className="text-sm font-semibold text-[#0b7275] hover:underline">SAULI</a>
        <h1 className="mt-5 text-3xl font-bold tracking-tight sm:text-4xl">Data Deletion Instructions</h1>
        <p className="mt-2 text-sm text-slate-500">Effective date: December 1, 2026</p>
        <div className="mt-8 space-y-6 text-[15px] leading-7 text-slate-700">
          <p>If you signed in to SAULI with Facebook and want your SAULI data deleted, you can submit a request directly to the SAULI project team.</p>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">How to request deletion</h2>
            <p>Email <a href="mailto:renrenofficial@gmail.com?subject=SAULI%20Data%20Deletion%20Request" className="font-medium text-[#087c80] underline">renrenofficial@gmail.com</a> with the subject <strong>SAULI Data Deletion Request</strong>. Include the email address associated with your SAULI account and indicate whether you want your SAULI account and associated records deleted or are requesting deletion of specific personal information. Do not include your Facebook password or unnecessary identity documents.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">What happens next</h2>
            <p>We may ask you to verify control of the account before processing your request. Once verified, we will review and delete eligible account and Facebook Login information, along with associated personal information where possible. Some limited records may need to be retained for legal obligations, security, item custody, incident investigation, or audit requirements. We will explain relevant limitations in our response.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">Remove Facebook access</h2>
            <p>You can separately disconnect SAULI in your Facebook settings under Apps and Websites. This stops future sharing through that connection but does not automatically remove data already stored by SAULI; use the email procedure above for a deletion request.</p>
          </section>
          <p>Read our <a href="/privacy-policy" className="font-medium text-[#087c80] underline">Privacy Policy</a> for more information about our data practices.</p>
        </div>
      </article>
    </main>
  );
}

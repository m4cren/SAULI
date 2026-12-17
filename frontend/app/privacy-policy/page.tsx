import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = {
  title: "Privacy Policy | SAULI",
  description: "How SAULI collects, uses, protects, and deletes personal data.",
};

const contact = "sauli.system@gmail.com";

export default function PrivacyPolicyPage() {
  return (
    <main className="min-h-screen bg-[#f5faf9] px-5 py-12 text-[#12323a] sm:py-16">
      <article className="mx-auto max-w-3xl rounded-2xl border border-[#d6e8e5] bg-white px-6 py-10 shadow-sm sm:px-10">
        <Link href="/" className="text-sm font-semibold text-[#0b7275] hover:underline">SAULI</Link>
        <h1 className="mt-5 text-3xl font-bold tracking-tight sm:text-4xl">Privacy Policy</h1>
        <p className="mt-2 text-sm text-slate-500">Updated: December 17, 2026</p>

        <div className="mt-8 space-y-7 text-[15px] leading-7 text-slate-700">
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">1. About SAULI</h2>
            <p>SAULI is a campus lost-and-found management research project developed by the SAULI project team at Laguna State Polytechnic University – San Pablo City Campus, Philippines. It helps users report missing items, search for possible matches, and coordinate secure storage and retrieval of found items. This notice describes how the SAULI project team processes personal data through the SAULI website and related kiosks.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">2. Information we collect</h2>
            <p>When you sign in with Google, Supabase Authentication receives basic account identity information, including your account identifier, email address, name, and available profile picture. SAULI uses this information to identify your account and support lost-and-found features. Existing Facebook-linked accounts may retain similar information from earlier sign-ins. SAULI does not receive your Google or Facebook password.</p>
            <p className="mt-2">When you use lost-and-found features, we process information you submit or generate, including missing-item reports, item descriptions and photographs, possible match decisions, ownership or retrieval confirmations, notifications, and transaction history. Our kiosk and security systems may also record item photographs, compartment activity, timestamps, device identifiers, error logs, and security-related records. Where surveillance cameras are used, relevant recordings may be reviewed by authorized personnel for item security and dispute resolution.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">3. Why we use information</h2>
            <p>We use the information to authenticate users; operate missing-item reports and item searches; analyze photographs to describe items and suggest potential matches; send relevant notifications; verify and record item deposits and retrievals; protect the cabinet and its users; troubleshoot and improve service reliability; and meet applicable legal obligations. Automated item matching assists the process but does not, by itself, establish ownership.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">4. Account sign-in</h2>
            <p>Google sign-in requests only basic identity and profile information for authentication. It does not give SAULI access to Gmail messages, Google Drive files, or unrelated Google services. Supabase manages the sign-in session. Existing Facebook sign-in may remain available for legacy accounts during the transition. Disconnecting a provider does not automatically delete SAULI records; you can request deletion below.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">5. Sharing and service providers</h2>
            <p>SAULI may use service providers for hosting, authentication and database storage, email notifications, and item-image analysis. These may include Vercel, Supabase, and notification or AI-service providers configured for the system. Authorized project personnel or campus staff may access information when necessary to operate lost-and-found and security processes. We do not sell personal information. Information may be processed on infrastructure outside the Philippines, subject to applicable safeguards.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">6. Retention and protection</h2>
            <p>We retain personal data only for as long as reasonably necessary for active reports, item custody, retrieval records, legitimate security and audit needs, and legal obligations. Records are deleted or de-identified when no longer required, where appropriate. We use access controls and other reasonable technical and organizational security measures, but no online system can guarantee absolute security.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">7. Your privacy rights</h2>
            <p>Subject to applicable law, including the Philippine Data Privacy Act of 2012 (Republic Act No. 10173), you may request information about our processing of your data, access or correction of your information, object to certain processing, or request erasure or other applicable remedies. We may ask for reasonable account verification before responding to protect your information from unauthorized requests.</p>
          </section>
          <section id="data-deletion">
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">8. Data deletion requests</h2>
            <p>To request deletion of your SAULI account information, email <a className="font-medium text-[#087c80] underline" href={`mailto:${contact}?subject=SAULI%20Data%20Deletion%20Request`}>{contact}</a> with the subject “SAULI Data Deletion Request.” Include the email address associated with your SAULI account and describe what you want deleted. Do not send passwords or access tokens. We verify account ownership and review eligible requests, subject to records that may need to be retained for security, disputes, or auditing. More information is available on our <Link href="/data-deletion" className="font-medium text-[#087c80] underline">Data Deletion Instructions</Link> page.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">9. Updates and contact</h2>
            <p>We may update this policy when SAULI features or data-handling practices change. The updated effective date will appear on this page. For privacy questions, access requests, corrections, complaints, or deletion requests, contact the SAULI project team at <a href={`mailto:${contact}`} className="font-medium text-[#087c80] underline">{contact}</a>.</p>
          </section>
        </div>
      </article>
    </main>
  );
}

import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = {
  title: "Terms of Service | SAULI",
  description: "Terms for using SAULI's campus lost-and-found website and kiosk.",
};

const contact = "sauli.system@gmail.com";

export default function TermsOfServicePage() {
  return (
    <main className="min-h-screen bg-[#f5faf9] px-5 py-12 text-[#12323a] sm:py-16">
      <article className="mx-auto max-w-3xl rounded-2xl border border-[#d6e8e5] bg-white px-6 py-10 shadow-sm sm:px-10">
        <Link href="/" className="text-sm font-semibold text-[#0b7275] hover:underline">SAULI</Link>
        <h1 className="mt-5 text-3xl font-bold tracking-tight sm:text-4xl">Terms of Service</h1>
        <p className="mt-2 text-sm text-slate-500">Updated: December 17, 2026</p>

        <div className="mt-8 space-y-7 text-[15px] leading-7 text-slate-700">
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">1. About SAULI</h2>
            <p>SAULI is a campus lost-and-found management research project developed by the SAULI project team at Laguna State Polytechnic University – San Pablo City Campus, Philippines. These Terms govern your use of SAULI&apos;s website, account features, and related lost-and-found kiosk services. Access may be limited to the project&apos;s participating campus locations and authorized users.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">2. Using the service</h2>
            <p>You may use SAULI to report missing belongings, review possible matches, submit found items through an available kiosk, and request retrieval of items you are entitled to collect. You agree to provide accurate information and follow applicable campus policies and staff instructions. Use of SAULI does not itself establish ownership of a found item.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">3. Accounts and sign-in</h2>
            <p>Some features require an account. Google sign-in is subject to Google&apos;s applicable terms; existing Facebook sign-in is subject to Facebook&apos;s applicable terms. You are responsible for maintaining access to your account, using it only for authorized purposes, and promptly reporting suspected misuse. Do not use another person&apos;s identity or attempt to bypass account or retrieval verification.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">4. Reports, photos, and item claims</h2>
            <p>Only submit descriptions, photos, and reports that are accurate to the best of your knowledge and that you have permission to share. Do not knowingly submit false claims, misleading images, confidential material, or unlawful content. SAULI may ask for additional information or staff review before releasing a found item. Please do not submit passwords, payment-card details, or other unnecessary sensitive information in an item description.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">5. AI-assisted matching</h2>
            <p>SAULI may use automated image recognition and item matching to suggest possible matches. These results can be incomplete or incorrect. A suggested match is not proof of ownership and does not guarantee that an item will be released. Item custody and retrieval remain subject to the project&apos;s verification and security procedures.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">6. Kiosk and cabinet safety</h2>
            <p>Use only the compartment and door authorized for your transaction. Do not force locks, interfere with sensors or wiring, remove another person&apos;s belongings, or attempt to access restricted hardware or software. Report a stuck door, misplaced item, or suspicious activity to authorized SAULI personnel instead of trying to bypass a safeguard.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">7. Availability and limitations</h2>
            <p>SAULI is a research and development system that may be tested, maintained, updated, or temporarily unavailable. Item recognition, notifications, storage availability, and retrieval times are not guaranteed. We aim to operate the service responsibly, but its accuracy and availability may be affected by technical errors or operational restrictions. Nothing in these Terms limits rights or responsibilities that cannot lawfully be excluded.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">8. Privacy and data deletion</h2>
            <p>Our <Link href="/privacy-policy" className="font-medium text-[#087c80] underline">Privacy Policy</Link> explains how personal information is processed, including information provided through Google or legacy Facebook sign-in. You may also consult our <Link href="/data-deletion" className="font-medium text-[#087c80] underline">Data Deletion Instructions</Link> to request deletion of eligible account information and related personal data.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">9. Restriction or suspension</h2>
            <p>Access may be restricted when reasonably necessary to protect users, investigate suspected misuse, secure found items, maintain the project, or comply with applicable rules or law. Where appropriate, users may contact the project team to ask about a restriction or report an error.</p>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-semibold text-[#12323a]">10. Changes and contact</h2>
            <p>These Terms may change as SAULI develops. Updated Terms will be posted on this page with a revised effective date. For questions about SAULI or these Terms, contact the SAULI project team at <a href={`mailto:${contact}`} className="font-medium text-[#087c80] underline">{contact}</a>.</p>
          </section>
        </div>
      </article>
    </main>
  );
}

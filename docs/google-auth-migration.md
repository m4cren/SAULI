# Google sign-in migration

SAULI uses the existing Supabase OAuth flow. Google Cloud redirects to the Supabase Auth callback (`/auth/v1/callback`); Supabase redirects to SAULI's `/auth/callback`, where the PKCE code is exchanged for a session. The claimant API verifies the Supabase access token through `/auth/v1/user`. The dedicated administrator still signs in with email and password, and requires its configured user ID plus trusted `app_metadata.sauli_role`.

The root page is public. Signed-in claimants continue to see the existing search homepage. Visitors see the same hero, search form layout, and navigation, with a dismissible sign-in dialog. Their form opens the sign-in dialog before any protected search request. Search, missing-item, retrieval, history, and admin routes retain their guards. The Google verification file at `/google88e117e669f21dbc.html` remains public.

## Existing Facebook accounts

Keep Facebook enabled in Supabase during the transition. The login page retains a secondary **Use an existing Facebook account** action so a current user can enter their original account. SAULI accepts Google and Facebook identities listed in Supabase-controlled `app_metadata.provider` or `app_metadata.providers`; user-editable metadata never grants administrator access.

Supabase can automatically link identities when its verified-email rules permit it. For different email addresses, manual linking is a separate Supabase feature that must be enabled and initiated from an already signed-in account; this repository does not enable it or merge accounts. Before relying on a linked Google sign-in for a legacy account, confirm the Supabase user ID and claimant history remain the same. If the IDs differ, stop and resolve the identity with the account owner; do not merge rows by email. See [Supabase identity linking](https://supabase.com/docs/guides/auth/auth-identity-linking).

## Deployment checks

1. Review the diff and run `npm test`, `npm run lint`, `npx tsc --noEmit`, and `npm run build` from `frontend/`. Run `..\.venv\Scripts\python.exe -m pytest` from `services/api/` on Windows.
2. Deploy the frontend and API through the normal project process. No database migration or ESP/Pi firmware update is needed for authentication.
3. Confirm `/`, the legal pages, and `/google88e117e669f21dbc.html` load without a session. Dismiss the dialog with its close icon and Escape; confirm it does not reopen until the visitor requests sign-in.
4. In an independent Google account, test Google consent, the callback, search, history, and account isolation. Test administrator email/password access separately and confirm a claimant cannot enter admin routes or APIs.
5. Test an existing Facebook account and, if linked, confirm the same Supabase user ID and history under Google. Keep the Facebook provider enabled until those accounts are accounted for.
6. Review the displayed Google branding, privacy, terms, deletion, and support information. After the required Google Search Console waiting period, request branding re-verification in Google Auth Platform.

The project owners should confirm the legal pages' descriptions of data retention, staff access, surveillance, and deletion handling before publication. Automated tests cannot verify live OAuth, a deployed domain, or external account linking.

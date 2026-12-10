"use client";

import { use } from "react";
import AuthGuard from "@/components/AuthGuard";
import RfpTicketDetailView from "@/components/RfpTicketDetail";
import SiteHeader from "@/components/SiteHeader";

export default function RfpTicketPage({
  params,
}: {
  params: Promise<{ ticketId: string }>;
}) {
  const { ticketId } = use(params);

  return (
    <AuthGuard>
      <SiteHeader current="rfp" />
      <main id="main" tabIndex={-1}>
        <header className="page-intro">
          <h1>RFP ticket</h1>
          <p>
            Intake and approval for this ticket. Values come only from the API;
            missing fields show as “not stated”. Department owners and the CEO
            act with an explicitly selected actor.
          </p>
        </header>
        <RfpTicketDetailView ticketId={ticketId} />
      </main>
      <footer className="site-footer">
        <p>© 2025 Brasaland. All rights reserved.</p>
      </footer>
    </AuthGuard>
  );
}

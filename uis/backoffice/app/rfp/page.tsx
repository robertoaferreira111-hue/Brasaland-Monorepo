"use client";

import { useState } from "react";
import AuthGuard from "@/components/AuthGuard";
import RfpTicketList from "@/components/RfpTicketList";
import RfpUpload from "@/components/RfpUpload";
import SiteHeader from "@/components/SiteHeader";
import { appHref } from "@/lib/session";

export default function RfpPage() {
  const [listKey, setListKey] = useState(0);

  return (
    <AuthGuard>
      <SiteHeader current="rfp" />
      <main id="main" tabIndex={-1}>
        <header className="page-intro">
          <h1>RFP intake</h1>
          <p>
            Marketing uploads catering and partnership RFPs. Intake runs in the
            background; open a ticket to read the Marketing-facing summary when
            it completes.
          </p>
        </header>
        <RfpUpload
          onUploaded={(ticketId) => {
            setListKey((value) => value + 1);
            window.location.assign(appHref(`/rfp/${ticketId}`));
          }}
        />
        <section className="panel" aria-labelledby="rfp-list-heading">
          <h2 id="rfp-list-heading">Tickets</h2>
          <p className="status-line">
            Newest first. Failed and stalled tickets are marked in the status
            column and notes. The list refreshes automatically while intake is
            running.
          </p>
          <RfpTicketList refreshKey={listKey} />
        </section>
      </main>
      <footer className="site-footer">
        <p>© 2025 Brasaland. All rights reserved.</p>
      </footer>
    </AuthGuard>
  );
}

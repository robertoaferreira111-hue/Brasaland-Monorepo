"use client";

import AuthGuard from "@/components/AuthGuard";
import ManagerChat from "@/components/ManagerChat";
import SiteHeader from "@/components/SiteHeader";

export default function ChatPage() {
  return (
    <AuthGuard>
      <SiteHeader current="chat" />
      <main id="main" tabIndex={-1}>
        <header className="page-intro">
          <h1>Manager chat</h1>
          <p>
            Ask the manager support agent about this location. Replies appear as
            they arrive. Send again to interrupt and correct the question.
          </p>
        </header>
        <ManagerChat />
      </main>
      <footer className="site-footer">
        <p>© 2025 Brasaland. All rights reserved.</p>
      </footer>
    </AuthGuard>
  );
}

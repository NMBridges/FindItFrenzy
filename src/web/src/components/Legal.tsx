export type LegalPage = "privacy" | "terms";

type LegalProps = {
  page: LegalPage;
};

const UPDATED = "December 15, 2026";

export function LegalLinks({ onOpen }: { onOpen: (page: LegalPage) => void }) {
  return (
    <footer className="legal-links">
      <button type="button" onClick={() => onOpen("privacy")}>Privacy Policy</button>
      <button type="button" onClick={() => onOpen("terms")}>Terms of Service</button>
    </footer>
  );
}

export function Legal({ page }: LegalProps) {
  return (
    <section className="panel legal">
      {page === "privacy" ? <Privacy /> : <Terms />}
      <p className="muted legal-updated">Last updated {UPDATED}</p>
    </section>
  );
}

function Privacy() {
  return (
    <>
      <h2>Privacy Policy</h2>
      <h3>Video</h3>
      <p>
        Your camera feed is used to run each round. We do not currently retain video. We may begin
        retaining video in the future to help improve the product, and we will update this policy
        when we do.
      </p>
      <h3>Victory images</h3>
      <p>
        We keep one image per round: the winning frame that shows the object being found. It is
        stored with the round and shown in your round history.
      </p>
      <h3>Upstream providers</h3>
      <p>
        Find it Frenzy relies on third-party providers to deliver video and analyze frames. We are
        not responsible for any data those providers retain.
      </p>
      <h3>Changes</h3>
      <p>We may change this policy at any time. Continuing to use Find it Frenzy means you accept the current version.</p>
    </>
  );
}

function Terms() {
  return (
    <>
      <h2>Terms of Service</h2>
      <h3>Using Find it Frenzy</h3>
      <p>
        By playing, you agree to these terms and to our Privacy Policy. Keep your camera feed
        appropriate. Players who show NSFW content may be removed from a round.
      </p>
      <h3>Your data</h3>
      <p>
        We do not currently retain video, but may do so in the future to help improve the product.
        We retain the victory image of each round.
      </p>
      <h3>Upstream providers</h3>
      <p>We are not responsible for any data retained by the third-party providers we rely on.</p>
      <h3>Changes</h3>
      <p>We may change these terms at any time. Continuing to use Find it Frenzy means you accept the current version.</p>
    </>
  );
}

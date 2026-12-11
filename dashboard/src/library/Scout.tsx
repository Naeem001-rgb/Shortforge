import {
  ArrowRight,
  ArrowUpRight,
  Check,
  Compass,
  Link2,
  ScanLine,
  Settings2,
} from "lucide-react";
import { installation } from "../installation";
import { CopyButton } from "../ui";
export function ScoutPage({ onImport }: { onImport: () => void }) {
  const { installed, scoutStoreUrl } = installation();
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>A little curiosity goes a long way.</h1>
          <p>Find YouTube Shorts and Instagram Reels that fit your criteria.</p>
        </div>
        <div className="library-heading-actions">
          <a
            className="button primary"
            href="https://www.youtube.com/shorts/"
            target="_blank"
            rel="noreferrer"
          >
            Open YouTube <ArrowUpRight size={17} />
          </a>
          <a
            className="button secondary"
            href="https://www.instagram.com/reels/"
            target="_blank"
            rel="noreferrer"
          >
            Open Instagram <ArrowUpRight size={17} />
          </a>
        </div>
      </div>
      <div className="scout-feature">
        <div className="scout-mark">
          <Compass size={70} strokeWidth={1} />
        </div>
        <div>
          <h2>Your next story is a scroll away.</h2>
          <p>
            Scout lives in your browser. It reads Shorts and Reels, checks your
            limits, and adds matches to this library.
          </p>
          <div className="scout-chips">
            <span>
              <Check size={14} /> Credits optional
            </span>
            <span>
              <Check size={14} /> Read-only browsing
            </span>
            <span>
              <Check size={14} /> No API key needed
            </span>
          </div>
        </div>
      </div>
      <div className="scout-columns">
        <section className="section-card">
          <h2>Connect Scout</h2>
          {installed ? (
            <>
              {scoutStoreUrl ? (
                <>
                  <p>
                    Add ShortForge Scout to Chrome, then open it from Chrome’s
                    extensions menu.
                  </p>
                  <a
                    className="button primary"
                    href={scoutStoreUrl}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Get Scout for Chrome <ArrowUpRight size={16} />
                  </a>
                </>
              ) : (
                <p>
                  If you already have ShortForge Scout, open it from Chrome’s
                  extensions menu. To save a video yourself, choose Add a video
                  in your Library and paste its link.
                </p>
              )}
              <p>
                Open a Short or Reel, pick your criteria in Scout, and choose
                Start to collect matches.
              </p>
            </>
          ) : (
            <ol className="setup-steps">
              <li>
                <span>1</span>
                <div>
                  <strong>Start ShortForge</strong>
                  <p>The startup script builds the extension for you.</p>
                  <CopyButton text="npm start" label="Copy start command" />
                </div>
              </li>
              <li>
                <span>2</span>
                <div>
                  <strong>Open Chrome’s extensions page</strong>
                  <p>
                    Type <code>chrome://extensions</code> in Chrome. Turn on
                    Developer mode.
                  </p>
                  <CopyButton text="chrome://extensions" label="Copy address" />
                </div>
              </li>
              <li>
                <span>3</span>
                <div>
                  <strong>Load the extension</strong>
                  <p>
                    Click Load unpacked, then choose the{" "}
                    <code>extension/dist</code> folder inside ShortForge.
                  </p>
                </div>
              </li>
              <li>
                <span>4</span>
                <div>
                  <strong>Find your starting point</strong>
                  <p>
                    Open a Short or Reel, or paste a creator’s YouTube channel
                    or Instagram account URL in Scout. Set your criteria and
                    press Start.
                  </p>
                </div>
              </li>
            </ol>
          )}
        </section>
        <section className="section-card">
          <h2>Choose how you discover</h2>
          <div className="feature-row">
            <ScanLine size={22} />
            <div>
              <h3>Choose an account or a feed</h3>
              <p>
                Paste an account URL in the extension to collect only its Shorts
                or Reels. Leave it empty to scout the current video feed.
              </p>
            </div>
          </div>
          <div className="feature-row">
            <Link2 size={22} />
            <div>
              <h3>Skip persistent captions</h3>
              <p>
                Brief captions only allows up to three seconds of on-screen text
                by default. Adjust the allowance in Scout. Local video analysis
                takes longer and is an estimate; unreadable videos are skipped.
              </p>
            </div>
          </div>
          <div className="feature-row">
            <Settings2 size={22} />
            <div>
              <h3>Your pace. Your criteria.</h3>
              <p>
                Start with 5,000 likes, 10,000 views, and 30 matches. Adjust
                these in the extension popup. Set a minimum to zero to ignore
                it, including hidden counts. Credits remain optional under
                Discovery preferences.
              </p>
            </div>
          </div>
          <p className="muted">
            YouTube and Instagram change their layouts. Run Scout’s Self-test if
            it stops finding videos.
          </p>
          <button className="button secondary" onClick={onImport}>
            Already have a link? Add it <ArrowRight size={16} />
          </button>
        </section>
      </div>
    </>
  );
}

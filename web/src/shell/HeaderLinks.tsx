// Two ways out of the header of both interfaces: the guide for a new reader
// and the source. On a phone the guide's link loses its longer half.
const SOURCE = "https://github.com/shAsh-cy/provenance-gate";

export function HeaderLinks() {
  return (
    <nav className="head-links" aria-label="About this project">
      <a href={`${SOURCE}/blob/main/docs/BEGINNERS_GUIDE.md`}>
        Guide<span className="head-links__more"> for beginners</span>
      </a>
      <a href={SOURCE}>GitHub</a>
    </nav>
  );
}

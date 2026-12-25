// The setup step on the Connect page for handing bigger jobs to an online helper. Same cards as first-run setup.
import { HelperLinkCard } from "./HelperLink.tsx";
import { useLinks } from "./linkApi.ts";
import { Card } from "./ui.tsx";

export function HandoffSetup({ refresh }: { refresh: () => Promise<void> }) {
  const { links, error, press } = useLinks(() => void refresh());

  return (
    <Card title="Hand bigger jobs to an online helper" subtitle="When a job is too much for this computer's model, Faraday offers one of these. It asks before every hand-off and never reads or stores their sign-ins. Checking one uses a little of your plan with it.">
      {error && <p className="fa-form-error">{error}</p>}
      <div className="fa-market-grid">
        {links?.map((link) => <HelperLinkCard key={link.id} link={link} press={press} />)}
      </div>
    </Card>
  );
}

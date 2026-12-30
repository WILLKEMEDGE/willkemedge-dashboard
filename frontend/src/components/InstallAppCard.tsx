import { Download, Smartphone } from "lucide-react";

import { Button, Card, CardHeader, CardTitle } from "@/components/ui";
import { promptInstall, useInstallState } from "@/lib/install";

/** Settings card for putting the dashboard on a phone's home screen. Hidden once installed. */
export default function InstallAppCard() {
  const state = useInstallState();
  if (state === "installed") return null;

  return (
    <Card padding="md">
      <CardHeader>
        <div className="flex items-center gap-2">
          <Smartphone className="h-4 w-4 text-sage-600" />
          <CardTitle>Install the app</CardTitle>
        </div>
        {state === "ready" && (
          <Button size="sm" onClick={() => void promptInstall()}>
            <Download className="h-3.5 w-3.5" /> Install app
          </Button>
        )}
      </CardHeader>
      {state === "ready" && (
        <p className="text-sm text-content-secondary">
          Open the dashboard from your home screen, full screen, like any other app.
        </p>
      )}
      {state === "ios" && (
        <>
          <ol className="list-decimal space-y-1 pl-5 text-sm text-content-secondary">
            <li>Open this page in Safari and tap the Share button.</li>
            <li>Choose <strong>Add to Home Screen</strong>, then tap <strong>Add</strong>.</li>
          </ol>
          <p className="mt-3 text-xs text-content-muted">You will need to sign in once more inside the app.</p>
        </>
      )}
      {state === "manual" && (
        <p className="text-sm text-content-secondary">
          Open this page in Chrome or Edge, then choose <strong>Install app</strong> or{" "}
          <strong>Add to Home screen</strong> from the browser menu.
        </p>
      )}
    </Card>
  );
}

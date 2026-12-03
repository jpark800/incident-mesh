import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type RosterEntry, type Settings } from "@/api";
import { Loading, PageTitle } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export function SettingsPage() {
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  return (
    <div>
      <PageTitle title="Settings">
        The on-call roster, in escalation order, and how long to wait for an
        acknowledgment before paging the next person.
      </PageTitle>
      {settings.data ? (
        <SettingsForm saved={settings.data} />
      ) : (
        <Loading error={settings.error} />
      )}
    </div>
  );
}

function SettingsForm({ saved }: { saved: Settings }) {
  const [roster, setRoster] = useState<RosterEntry[]>(saved.roster);
  const [minutes, setMinutes] = useState(String(saved.escalation_minutes));
  const client = useQueryClient();
  const save = useMutation({
    mutationFn: api.saveSettings,
    onSuccess: (settings) => {
      client.setQueryData(["settings"], settings);
    },
  });

  function change(index: number, field: keyof RosterEntry, value: string) {
    setRoster(
      roster.map((person, i) =>
        i === index
          ? { ...person, [field]: field === "name" ? value : value || null }
          : person,
      ),
    );
  }

  function move(index: number, by: number) {
    const moved = [...roster];
    [moved[index], moved[index + by]] = [moved[index + by], moved[index]];
    setRoster(moved);
  }

  return (
    <form
      className="space-y-6"
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate({ roster, escalation_minutes: Number(minutes) });
      }}
    >
      <Card>
        <CardHeader>
          <CardTitle>On-call roster</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          {roster.length === 0 && (
            <p className="text-muted-foreground">
              Nobody is on the roster, so pages reach only this inbox and nobody
              can approve an action.
            </p>
          )}
          <ol className="space-y-4">
            {roster.map((person, index) => (
              <li
                key={index}
                aria-label={`Person ${String(index + 1)}`}
                className="grid items-end gap-3 md:grid-cols-[2rem_1fr_1fr_1fr_auto]"
              >
                <span className="pb-2 font-mono text-muted-foreground">
                  {index + 1}
                </span>
                <Field
                  label="Name"
                  value={person.name}
                  required
                  onChange={(value) => {
                    change(index, "name", value);
                  }}
                />
                <Field
                  label="Slack ID"
                  value={person.slack_id ?? ""}
                  onChange={(value) => {
                    change(index, "slack_id", value);
                  }}
                />
                <Field
                  label="Email"
                  type="email"
                  value={person.email ?? ""}
                  onChange={(value) => {
                    change(index, "email", value);
                  }}
                />
                <div className="flex gap-1">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={index === 0}
                    onClick={() => {
                      move(index, -1);
                    }}
                  >
                    Up
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={index === roster.length - 1}
                    onClick={() => {
                      move(index, 1);
                    }}
                  >
                    Down
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={() => {
                      setRoster(roster.filter((_, i) => i !== index));
                    }}
                  >
                    Remove
                  </Button>
                </div>
              </li>
            ))}
          </ol>
          <Button
            type="button"
            variant="secondary"
            onClick={() => {
              setRoster([...roster, { name: "", slack_id: null, email: null }]);
            }}
          >
            Add person
          </Button>
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>Escalation</CardTitle>
        </CardHeader>
        <CardContent className="max-w-xs">
          <Field
            label="Escalation timeout in minutes"
            type="number"
            value={minutes}
            required
            onChange={setMinutes}
          />
        </CardContent>
      </Card>
      <div className="flex items-center gap-4">
        <Button type="submit" disabled={save.isPending}>
          Save settings
        </Button>
        {save.isSuccess && (
          <p role="status" className="text-sea-green-text">
            Saved
          </p>
        )}
        {save.error && (
          <p role="alert" className="text-raspberry-text">
            {save.error.message}
          </p>
        )}
      </div>
    </form>
  );
}

function Field({
  label,
  value,
  onChange,
  type = "text",
  required = false,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  type?: string;
  required?: boolean;
}) {
  return (
    <Label className="flex flex-col items-start gap-1.5">
      <span>{label}</span>
      <Input
        type={type}
        value={value}
        required={required}
        min={type === "number" ? "0.1" : undefined}
        step={type === "number" ? "any" : undefined}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      />
    </Label>
  );
}

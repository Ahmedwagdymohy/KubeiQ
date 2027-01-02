import type { ReactNode } from "react";

import { Screen } from "@/components/blocks";
import { CommandBlock } from "@/components/command-block";
import { FieldHero } from "@/components/field-hero";
import { rise } from "@/components/ui";
import { pageMeta } from "@/lib/meta";
import {
  CONNECT_SCRIPT_URL,
  DOCS_URL,
  FREE_LIMITS,
  GITHUB_URL,
  guide,
  HELM_COMMAND,
  INSTALL_COMMAND,
  READONLY_ROLE_URL,
  RELEASE_TAG,
  UNINSTALL_COMMAND,
  VERIFIED_URL,
} from "@/lib/site";

export const metadata = pageMeta({
  title: "Install",
  description:
    "Install KubeiQ with one command on a laptop, a server or a Kubernetes cluster, connect a cluster, and keep it backed up and up to date.",
  path: "/install",
});

function Step({ title, children, i, id }: { title: string; children: ReactNode; i: number; id?: string }) {
  return (
    <li id={id} data-rise style={rise(i)} className="flex scroll-mt-8 flex-col gap-4 py-10 first:pt-0">
      <h2 className="text-[clamp(26px,2.4vw,38px)] font-extrabold leading-[1.05] tracking-[-0.03em]">{title}</h2>
      <div className="flex min-w-0 flex-col gap-4 text-lg leading-relaxed">{children}</div>
    </li>
  );
}

function Code({ children }: { children: ReactNode }) {
  return <code className="rounded bg-surface-2 px-1.5 py-0.5 font-mono text-base">{children}</code>;
}

const h2 = "text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]";
const h3 = "text-[clamp(26px,2.4vw,38px)] font-extrabold leading-[1.05] tracking-[-0.03em]";

export default function InstallPage() {
  return (
    <>
      <FieldHero
        lines={["Install", "KubeiQ"]}
        size="title"
        stack
        shape="screen"
        action={null}
        sentence="One command installs every KubeiQ product on your laptop or server. A Helm chart does the same in a cluster"
        figure={
          <Screen
            dark="/screens/doctor-incident-dark.webp"
            light="/screens/doctor-incident-light.webp"
            alt="Cluster Doctor with a root cause and the commands to fix it"
            priority
            sizes="(min-width: 768px) 44vw, 86vw"
          />
        }
      >
        <div data-rise className="relative w-full md:max-w-[56%] lg:max-w-[52vw]">
          <CommandBlock commands={[INSTALL_COMMAND]} />
        </div>
      </FieldHero>

      <section data-reveal className="frame grid gap-12 pt-[clamp(96px,12vw,200px)] md:grid-cols-12 md:gap-6">
        <div className="md:col-span-5">
          <div className="flex flex-col gap-4 md:sticky md:top-8">
            <Screen dark="/screens/overview-dark.webp" light="/screens/overview-light.webp" alt="The KubeiQ Overview of a cluster with its failing workloads and why each one fails" />
            <p className="text-base text-muted">Five steps to the Overview, the same on a laptop or a server</p>
          </div>
        </div>

        <ol className="flex min-w-0 flex-col md:col-span-6 md:col-start-7">
          <Step i={0} title="Check the Requirements">
            <ul className="flex list-disc flex-col gap-2 pl-5">
              <li>Docker with Compose v2, running</li>
              <li>git</li>
              <li>
                Optional: a kubeconfig in <Code>~/.kube</Code>. KubeiQ reads it, and never writes to it. You
                can also connect clusters after the install
              </li>
            </ul>
            <p className="text-muted">
              No Docker, or want KubeiQ inside a cluster?{" "}
              <a href="#helm" className="font-semibold text-ink underline decoration-2 underline-offset-4">
                Install it with Helm
              </a>
            </p>
          </Step>

          <Step i={1} title="Run the Installer">
            <CommandBlock commands={[INSTALL_COMMAND]} />
            <p>
              It downloads KubeiQ to <Code>~/kubeiq</Code>, generates a master key, an encryption key and a
              database password, pulls the KubeiQ images and starts the app, the API, Postgres and a proxy
              with Docker Compose. If no image is published for the version you asked for, it builds the
              images on your machine, which takes a few minutes
            </p>
            <p>Port 3000 already in use? Choose another one:</p>
            <CommandBlock commands={["export KUBEIQ_PORT=3001", INSTALL_COMMAND]} />
          </Step>

          <Step i={2} title="Sign In">
            <p>
              Open <Code>http://localhost:3000</Code>, or the server&apos;s address from another machine, and
              sign in as <Code>admin</Code> with the master key the installer prints. The key is also saved
              as <Code>KUBEIQ_MASTER_KEY</Code> in <Code>~/kubeiq/backend/.env</Code>
            </p>
            <p>
              The first sign-in opens Welcome, where you create your project and add its clusters. The free
              plan includes any number of users, {FREE_LIMITS.projects} project and {FREE_LIMITS.clusters} clusters
            </p>
          </Step>

          <Step i={3} id="connect" title="Connect a Cluster">
            <p>
              Clusters in your kubeconfig can be added as they are. For any other cluster, Settings, Clusters
              shows one command with a one-time code. Run it where <Code>kubectl</Code> already reaches the
              cluster:
            </p>
            <CommandBlock commands={["curl -fsSL https://<your-kubeiq>/api/v1/connect.sh | sh -s -- --code <code>"]} />
            <p>
              It creates a namespace called <Code>kubeiq</Code> with a service account that holds the{" "}
              <a href={READONLY_ROLE_URL} className="font-semibold underline decoration-2 underline-offset-4">
                read-only role
              </a>{" "}
              (no access to Secrets) and hands that access to KubeiQ. KubeiQ saves the cluster only once it
              can reach it, and never gets your own credentials. When KubeiQ and minikube run in Docker on
              the same machine, the command links their networks
            </p>
            <p>
              If that machine cannot reach KubeiQ, the published script prints a kubeconfig that you add in
              Settings, Clusters:
            </p>
            <CommandBlock commands={[`curl -fsSL ${CONNECT_SCRIPT_URL} | sh -s -- --name prod > kubeiq-prod.yaml`]} />
            <p>
              For a private cluster that KubeiQ cannot reach, choose Agent in the same dialog. One{" "}
              <Code>kubectl apply</Code> installs a small agent that connects out to KubeiQ, with the same
              read-only role. The cluster opens no port, and KubeiQ stores no credentials for it
            </p>
            <figure className="ring-1 ring-border">
              <Screen
                dark="/screens/agent-dark.webp"
                light="/screens/agent-light.webp"
                alt="The Add a Cluster dialog in KubeiQ with five ways to connect: Command, Kubeconfig, Token, Cloud Identity and Agent"
                sizes="(min-width: 1024px) 50vw, 100vw"
              />
            </figure>
            <p>
              Add <Code>--changes</Code> to also allow the changes Cluster Manager offers. Run the script
              with <Code>--remove</Code> to take the access away again
            </p>
          </Step>

          <Step i={4} title="Run a Scan, Then Add a Model">
            <p>
              Open Cluster Doctor, pick a cluster and a namespace, and start a scan. Without an AI model,
              KubeiQ still finds known failures and gives you the fix command
            </p>
            <p>
              A model adds the assistant and a deeper look at unclear cases. Add it in Settings, AI Model, or
              set it in <Code>~/kubeiq/backend/.env</Code>, for example:
            </p>
            <CommandBlock commands={["KUBEIQ_LLM_MODEL=openai/gpt-4.1", "KUBEIQ_LLM_API_KEY=<your-api-key>"]} />
            <p>Then apply it:</p>
            <CommandBlock commands={["cd ~/kubeiq && docker compose up -d"]} />
            <p>
              Anthropic, OpenRouter, Azure, Bedrock, Gemini, Ollama and LiteLLM proxies work too. The file
              lists an example for each
            </p>
          </Step>
        </ol>
      </section>

      <section id="helm" data-reveal className="mt-[clamp(96px,12vw,200px)] scroll-mt-0 bg-surface">
        <div className="frame grid gap-12 py-[clamp(56px,8vw,120px)] md:grid-cols-12 md:gap-6">
          <div className="flex flex-col gap-5 md:col-span-5">
            <h2 data-rise className={h2}>
              On Kubernetes, With Helm
            </h2>
            <p data-rise style={rise(1)} className="max-w-[44ch] text-lg leading-relaxed">
              The same platform with every product, in one pod. The cluster it runs in is connected from the
              start, read-only. It needs Kubernetes 1.29, Helm 3.8 and a StorageClass for one 10 GiB volume
            </p>
            <p data-rise style={rise(2)} className="max-w-[44ch] text-lg leading-relaxed">
              The{" "}
              <a href={guide("helm")} className="font-semibold underline decoration-2 underline-offset-4">
                Helm guide
              </a>{" "}
              covers an Ingress or Gateway, your own Postgres, backups and upgrades
            </p>
            <p data-rise style={rise(2)} className="max-w-[44ch] text-base leading-relaxed text-muted">
              The chart has run on kind. Nobody has recorded a run on GKE, EKS or AKS yet:{" "}
              <a href={VERIFIED_URL} className="font-semibold text-ink underline decoration-2 underline-offset-4">
                Verified Environments
              </a>{" "}
              keeps the list
            </p>
          </div>
          <ol data-rise style={rise(1)} className="flex min-w-0 flex-col gap-8 text-lg leading-relaxed md:col-span-6 md:col-start-7">
            <li className="flex min-w-0 flex-col gap-3">
              <p>Install it in the cluster your kubectl points at</p>
              <CommandBlock commands={[HELM_COMMAND]} />
            </li>
            <li className="flex min-w-0 flex-col gap-3">
              <p>
                Forward a port, then open <Code>http://localhost:3000</Code>
              </p>
              <CommandBlock commands={["kubectl -n kubeiq-system port-forward service/kubeiq 3000:80"]} />
            </li>
            <li className="flex min-w-0 flex-col gap-3">
              <p>
                Read the master key and sign in as <Code>admin</Code>
              </p>
              <CommandBlock commands={["kubectl -n kubeiq-system exec kubeiq-0 -c backend -- cat /data/.kubeiq-master-key"]} />
            </li>
          </ol>
        </div>
      </section>

      <section data-reveal className="frame flex flex-col gap-14 pt-[clamp(96px,12vw,200px)]">
        <div className="grid gap-5 md:grid-cols-12">
          <h2 data-rise className={`${h2} md:col-span-6`}>
            Running It for Real
          </h2>
          <p data-rise style={rise(1)} className="max-w-[46ch] text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
            With Docker, a laptop and a server get the same stack: one proxy in front of the app
            and the API, and Postgres with its own volume. The{" "}
            <a href={DOCS_URL} className="font-semibold underline decoration-2 underline-offset-4">
              docs
            </a>{" "}
            go further
          </p>
        </div>

        <div className="grid gap-x-6 gap-y-14 md:grid-cols-2">
          <div id="https" data-rise className="flex min-w-0 scroll-mt-8 flex-col gap-4">
            <h3 className={h3}>HTTPS With a Domain</h3>
            <p className="max-w-[52ch] text-lg leading-relaxed">
              Point a domain at the server, open ports 80 and 443, and set the domain before you run the
              installer. The proxy gets a certificate by itself and KubeiQ answers on{" "}
              <Code>https://kubeiq.example.com</Code>
            </p>
            <CommandBlock commands={["export KUBEIQ_DOMAIN=kubeiq.example.com", INSTALL_COMMAND]} />
          </div>

          <div id="version" data-rise style={rise(1)} className="flex min-w-0 scroll-mt-8 flex-col gap-4">
            <h3 className={h3}>Pin a Version</h3>
            <p className="max-w-[52ch] text-lg leading-relaxed">
              Without a version the installer takes the latest code on the main branch. Name a release tag
              to install that release and its images
            </p>
            <CommandBlock commands={[`export KUBEIQ_REF=${RELEASE_TAG}`, INSTALL_COMMAND]} />
          </div>

          <div id="backup" data-rise className="flex min-w-0 scroll-mt-8 flex-col gap-4">
            <h3 className={h3}>Back Up</h3>
            <p className="max-w-[52ch] text-lg leading-relaxed">
              Save the database and the two settings files. <Code>backend/.env</Code> holds the master key
              and the encryption key: without that key, saved AI keys and kubeconfigs cannot be read
            </p>
            <CommandBlock
              commands={[
                "cd ~/kubeiq",
                "docker compose exec -T postgres pg_dump -U kubeiq kubeiq | gzip > kubeiq-$(date +%F).sql.gz",
                "cp .env backend/.env /path/to/backups/",
              ]}
            />
          </div>

          <div id="upgrade" data-rise style={rise(1)} className="flex min-w-0 scroll-mt-8 flex-col gap-4">
            <h3 className={h3}>Upgrade</h3>
            <p className="max-w-[52ch] text-lg leading-relaxed">
              Back up, then run the installer again, with <Code>KUBEIQ_REF</Code> set if you pin versions.
              It fetches that version, pulls its images and restarts KubeiQ, which updates its database
              when it starts. Your keys, port and domain are kept
            </p>
            <CommandBlock commands={[INSTALL_COMMAND]} />
          </div>

          <div data-rise className="flex min-w-0 flex-col gap-4">
            <h3 className={h3}>Logs and Stopping</h3>
            <p className="max-w-[52ch] text-lg leading-relaxed">
              Both keep your data. Start KubeiQ again with <Code>docker compose up -d</Code>
            </p>
            <CommandBlock commands={["cd ~/kubeiq && docker compose logs -f", "cd ~/kubeiq && docker compose down"]} />
          </div>

          <div id="uninstall" data-rise style={rise(1)} className="flex min-w-0 scroll-mt-8 flex-col gap-4">
            <h3 className={h3}>Uninstall</h3>
            <p className="max-w-[52ch] text-lg leading-relaxed">
              The uninstaller asks first. It removes KubeiQ&apos;s containers, its network, its volumes with
              the database, its own images and <Code>~/kubeiq</Code>. It keeps the Postgres and Caddy
              images, your <Code>~/.kube</Code> and your clusters. Add <Code>--keep-data</Code> to keep the
              database and settings, or <Code>--dry-run</Code> to only see the list
            </p>
            <CommandBlock commands={[UNINSTALL_COMMAND, `${UNINSTALL_COMMAND} -s -- --keep-data`]} />
            <p className="max-w-[52ch] text-base leading-relaxed text-muted">
              The access a cluster gave KubeiQ is removed per cluster, with the connect script and{" "}
              <code className="font-mono text-[15px]">--remove</code>
            </p>
          </div>
        </div>
      </section>

      <section data-reveal className="mt-[clamp(96px,12vw,200px)] grid md:grid-cols-2">
        <div className="frame flex min-w-0 flex-col gap-4 bg-surface py-12 md:py-16">
          <h2 data-rise className={h3}>
            Run From a Clone
          </h2>
          <p data-rise className="max-w-[52ch] text-lg leading-relaxed">
            To try KubeiQ without the installer, clone it and start it. This skips the generated secrets:
            Postgres gets its default password, and KubeiQ creates its keys on first start. The last
            command prints the master key. Use the installer on a server
          </p>
          <CommandBlock
            commands={[
              `git clone ${GITHUB_URL}.git ~/kubeiq`,
              "cd ~/kubeiq && docker compose up --build -d",
              "docker compose exec backend cat /data/.kubeiq-master-key",
            ]}
          />
        </div>
        <div className="frame flex flex-col gap-4 bg-surface-2 py-12 md:py-16">
          <h2 data-rise className={h3}>
            From the Command Line
          </h2>
          <p data-rise className="max-w-[44ch] text-lg leading-relaxed">
            <Code>kubeiq diagnose</Code> asks your KubeiQ from a terminal or a pipeline, and exits with 1 when
            something is broken. It is a kubectl plugin too. The{" "}
            <a href={guide("cli")} className="font-semibold underline decoration-2 underline-offset-4">
              guide
            </a>{" "}
            says how to get it
          </p>
          <p data-rise className="max-w-[44ch] text-lg leading-relaxed">
            Stuck on a step? The{" "}
            <a href={DOCS_URL} className="font-semibold underline decoration-2 underline-offset-4">
              docs
            </a>{" "}
            cover connecting clusters, AI models, alerts and troubleshooting
          </p>
        </div>
      </section>
    </>
  );
}

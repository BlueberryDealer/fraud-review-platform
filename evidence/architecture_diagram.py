"""Architecture diagram for the deployed fraud review platform; flow numbers match report Section 2.2."""
from pathlib import Path
W, H = 1700, 1170
INK = "#1B1E26"; MUTE = "#6E7585"; LINE = "#C9CFDA"
BLUE = "#3B6FA8"; BLUEBG = "#F2F6FB"; GREEN = "#3F7D52"; GREENBG = "#F1F8F3"
PURPLE = "#7C5899"; PURPLEBG = "#F7F3FA"; AMBER = "#B07A18"; AMBERBG = "#FDF6E8"; RED = "#B3202B"; GREY = "#8A909C"
o = []
def esc(t): return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
def rect(x, y, w, h, fill="#FFF", stroke=LINE, sw=1.4, rx=5, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d}/>')
def txt(x, y, t, size=13, weight=400, fill=INK, anchor="start", mono=False):
    fam = ' font-family="Consolas, monospace"' if mono else ""
    o.append(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{fill}" text-anchor="{anchor}"{fam}>{esc(t)}</text>')
def node(x, y, w, h, title, lines, accent, bg="#FFF", codes=(), dash=None):
    rect(x, y, w, h, bg, LINE, dash=dash)
    o.append(f'<rect x="{x}" y="{y}" width="4" height="{h}" rx="2" fill="{accent}"/>')
    txt(x + 15, y + 21, title, 13, 600); yy = y + 38
    for l in lines: txt(x + 15, yy, l, 11.5, 400, MUTE); yy += 16
    for c in codes: txt(x + 15, yy, c, 10.5, 400, BLUE, mono=True); yy += 15
def arrow(x1, y1, x2, y2, dash=None, both=False):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    start = ' marker-start="url(#a)"' if both else ""
    o.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#7A8090" stroke-width="1.5" marker-end="url(#a)"{start}{d}/>')
def tag(x, y, n):
    o.append(f'<circle cx="{x}" cy="{y}" r="10" fill="#FFF" stroke="#7A8090" stroke-width="1.2"/>')
    txt(x, y + 4, str(n), 10.5, 700, INK, "middle")

o.append(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" font-family="Segoe UI, Calibri, Arial, sans-serif">')
o.append('<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 z" fill="#7A8090"/></marker></defs>')
o.append(f'<rect width="{W}" height="{H}" fill="#FFF"/>')
txt(30, 40, "Fraud review platform — deployed architecture", 19, 700)
txt(30, 62, "AWS ap-southeast-1 (Singapore). Dashed borders are trust boundaries; numbered flows match report Section 2.2; names match the AWS resources and repository paths.", 12.5, 400, MUTE)

# Actors
cx, cy = 92, 250
o.append(f'<circle cx="{cx}" cy="{cy-34}" r="13" fill="#FFF" stroke="{INK}" stroke-width="1.8"/>')
o.append(f'<path d="M{cx} {cy-21} L{cx} {cy+14} M{cx-20} {cy-6} L{cx+20} {cy-6} M{cx} {cy+14} L{cx-16} {cy+42} M{cx} {cy+14} L{cx+16} {cy+42}" stroke="{INK}" stroke-width="1.8" fill="none" stroke-linecap="round"/>')
txt(cx, cy + 64, "Fraud analyst", 13, 600, INK, "middle"); txt(cx, cy + 81, "browser, any network", 11.5, 400, MUTE, "middle")
node(18, 430, 160, 104, "Transaction feed", ["replay script on a", "team laptop; sends", "the ingest key"], PURPLE, PURPLEBG, ["replay_transactions.py"])

# Region and VPC
rect(196, 88, 1106, 800, "#FCFCFD", "#9AA2B1", 1.6, 8); txt(212, 112, "AWS Region — ap-southeast-1 (Singapore)", 13, 700)
rect(214, 126, 720, 744, "#FBFCFE", BLUE, 1.6, 6, "6 4"); txt(230, 149, "VPC fraud-review-vpc  10.0.0.0/16 — trust boundary", 12.5, 700, BLUE)
node(238, 162, 672, 80, "Application Load Balancer  fraud-review-alb", [
    "HTTPS 443 (self-signed certificate) · HTTP 80 redirects · open to the internet",
    "Cognito sign-in on every path · /api/transactions: team IPs only, else 403"], BLUE, BLUEBG)

ZY, ZH = 262, 470
for x, az, pub, priv in ((238, "a", "10.0.1.0/24", "10.0.11.0/24"), (580, "b", "10.0.2.0/24", "10.0.12.0/24")):
    rect(x, ZY, 330, ZH, "#FFF", "#B9C2D2", 1.3, 5, "5 4"); txt(x + 14, ZY + 22, f"Zone ap-southeast-1{az}", 11.5, 700, MUTE)
    rect(x + 12, ZY + 34, 306, 266, "#F9FBF9", "#CFD8D1", 1.1, 4); txt(x + 24, ZY + 52, f"Public subnet {pub}", 10.5, 600, MUTE)
    rect(x + 12, ZY + 312, 306, 146, "#FAF9FC", "#D6D1DD", 1.1, 4); txt(x + 24, ZY + 330, f"Private {priv} · no route out", 10.5, 600, MUTE)
web_lines = ["scores each transaction on arrival", "non-root · read-only · 0.5 vCPU, 1 GB"]
node(262, 322, 282, 104, "ECS Fargate — web service", web_lines, GREEN, GREENBG, ["fraud-review · 2–4 tasks"])
node(604, 322, 282, 104, "ECS Fargate — web service", web_lines, GREEN, GREENBG, ["fraud-review · 2–4 tasks"])
node(604, 440, 282, 112, "ECS Fargate — agent worker", ["takes High-risk cases from the queue;", "no inbound access · 1 task"], PURPLE, PURPLEBG, ["fraud-review-agent", "src/run_agent_worker.py"])
node(262, 602, 282, 104, "No database instance", ["reserved for a Multi-AZ standby,", "which needs a paid account plan"], GREY, "#FFFFFF", dash="4 3")
node(604, 602, 282, 104, "RDS PostgreSQL  fraud-review-db", ["single-AZ, db.t4g.micro, encrypted,", "TLS required, daily backups"], BLUE, BLUEBG, ["schema v3: cases, reviews, queue,", "events, investigations"])

rect(238, 744, 672, 112, "#FFFFFF", LINE, 1.2, 5); txt(252, 766, "Security group chain", 12, 700)
for i, line in enumerate(["fraud-alb-sg    443 and 80 from anywhere (sign-in enforced)",
                          "fraud-task-sg   8765 from fraud-alb-sg only",
                          "fraud-agent-sg  no inbound rules",
                          "fraud-db-sg     5432 from fraud-task-sg and fraud-agent-sg only; no outbound"]):
    txt(252, 788 + i * 18, line, 11.5, 400, INK, mono=True)

# Regional services — ordered so arrows do not cross; 424-500 is the lane for flow 7
RX, RW = 960, 318
node(RX, 140, RW, 66, "Amazon Cognito + Lambda", ["sign-in by emailed one-time code; sign-up", "limited to SIT addresses by a Lambda function"], AMBER, AMBERBG)
node(RX, 214, RW, 56, "Application Auto Scaling", ["web service 2–4 tasks, 50 requests/task"], PURPLE, PURPLEBG)
node(RX, 278, RW, 82, "Amazon SQS", ["fraud-review-investigations", "dead-letter queue after 4 receives"], PURPLE, PURPLEBG, ["src/investigation.py"])
node(RX, 368, RW, 56, "Amazon ECR  fraud-review", ["immutable tags, scan on push"], GREEN, GREENBG)
node(RX, 500, RW, 66, "AWS Secrets Manager", ["database-url, write-token,", "ingest-key, anthropic-api-key"], AMBER, AMBERBG)
node(RX, 574, RW, 66, "Amazon CloudWatch and SNS", ["logs /ecs/fraud-review (14 days); 6 alarms on", "web, queue and database, emailed both ways"], GREEN, GREENBG)
node(RX, 650, RW, 118, "AWS IAM", ["execution role: pull image, write logs,", "read the 4 named secrets", "web task role: send to the queue only",
                                  "agent task role: read the queue only", "push user: one ECR repository; Lambda: logs only"], AMBER, AMBERBG)

# Outside AWS
rect(1322, 88, 360, 304, "#FFF", GREY, 1.5, 8, "6 4"); txt(1338, 112, "Development — outside AWS", 13, 700)
node(1340, 124, 324, 84, "Model training, run once", ["IEEE-CIS data, chronological split,", "test set evaluated once"], PURPLE, PURPLEBG, ["analytics/*.py"])
node(1340, 214, 324, 84, "Trained model file", ["copied into the image, which the team", "builds and pushes tagged by commit"], PURPLE, PURPLEBG, ["src/models/scoring-model-v3"])
node(1340, 304, 324, 84, "Continuous integration", ["tests on SQLite and PostgreSQL,", "container build on every push"], GREEN, GREENBG, [".github/workflows/tests.yml"])
rect(1322, 404, 360, 152, "#FFF", RED, 1.5, 8, "6 4"); txt(1502, 424, "Outside the trust boundary", 12, 700, RED, "middle")
node(1340, 432, 324, 112, "Anthropic API — Claude Sonnet 5", ["evidence only, never the score;", "key from Secrets Manager;", "reply untrusted until citations verified"], AMBER, AMBERBG, ["src/anthropic_agent.py"])

# Flows
arrow(132, 230, 238, 190); tag(184, 210, 1)
arrow(910, 172, 960, 166, both=True); txt(935, 158, "sign-in", 9.5, 400, MUTE, "middle")
arrow(178, 470, 238, 228); tag(206, 350, 3)
arrow(440, 242, 440, 322); tag(440, 300, 2); arrow(780, 242, 780, 322)
arrow(470, 426, 640, 602); tag(540, 500, 4); tag(566, 527, 9)
arrow(960, 242, 886, 336); tag(923, 289, 12)
arrow(886, 372, 960, 304); tag(923, 338, 5)
arrow(960, 346, 886, 452); tag(918, 404, 6)
arrow(886, 470, 1340, 470); tag(1110, 470, 7)
arrow(960, 522, 886, 500); tag(923, 511, 10)
arrow(886, 540, 960, 604); tag(923, 572, 11)
arrow(745, 552, 745, 602); tag(745, 577, 8)
arrow(1502, 208, 1502, 214)
arrow(1340, 268, 1278, 396); txt(1320, 340, "build", 9.5, 400, MUTE, "middle")

# Legend
ly = 922
txt(30, ly - 18, "Request and data flow (report Section 2.2)", 12.5, 700, MUTE)
F = ["Analyst reaches the load balancer over HTTPS and signs in with an emailed code (SIT addresses only)",
     "Load balancer forwards signed-in requests to a healthy web task",
     "Transactions arrive: a team-address feed with the ingest key, or a signed-in analyst's upload",
     "Web service scores each transaction and stores the case and its evidence over TLS",
     "Each High-risk case is sent to the investigation queue",
     "Agent worker receives the case and reads its evidence",
     "Worker sends the evidence, never the score, to Claude Sonnet 5 over HTTPS",
     "Citations verified; report and trace stored; failures retried 3 times, then dead-lettered",
     "Analyst reads the case and AI report and saves a versioned decision",
     "Secrets injected at task start; images pulled from ECR",
     "Logs and metrics to CloudWatch; 6 alarms email the team on failure and recovery",
     "Web service scaled between 2 and 4 tasks by request load"]
for i, f in enumerate(F):
    x = 30 + (i % 2) * 830; y = ly + (i // 2) * 26
    tag(x + 10, y - 4, i + 1); txt(x + 28, y, f, 12, 400, INK)

txt(30, H - 40, "Tasks run in public subnets with public IPs instead of a NAT gateway (about USD 1 a day per zone); their security groups admit only the load balancer, or nothing.", 11, 400, MUTE)
txt(30, H - 22, "Personal AWS account on the free plan: the database is single-AZ. No domain is registered, so the HTTPS certificate is self-signed.", 11, 400, MUTE)
o.append("</svg>")
open(str(Path(__file__).with_name("architecture.svg")), "w", encoding="utf-8").write("\n".join(o))
import cairosvg
cairosvg.svg2png(url=str(Path(__file__).with_name("architecture.svg")), write_to="architecture.png", scale=2, background_color="white")
print("ok")

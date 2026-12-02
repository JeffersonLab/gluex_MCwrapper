#!/usr/bin/env python3
##########################################################################################################################
#
# MCHeldReasons.py -- report HTCondor's JobStatus/HoldReason for every attempt currently Held
#
#   Finds Attempts with Status 5 (Held) on this submit host, optionally only those created in a window (condor_history
#   does not apply here: these jobs are still queued), asks condor_q for each one's JobStatus/HoldReason/HoldReasonCode,
#   and writes a single text report, then ships it the same way MCFailedLogs.py ships its tarball (scp to LOGS_DEST).
#
#   Run on the submit host (it needs condor_q). Companion to MCFailedLogs.py; invoked the same way by
#   MCLogLibrarian.py for LogRequests rows with Kind='held_reasons'.
#
#   Examples:
#     MCHeldReasons.py                      every held attempt on this host
#     MCHeldReasons.py --since "2026-12-01 10:00"   held attempts created since then
#     MCHeldReasons.py --any-host           every held attempt regardless of SubmitHost
#     MCHeldReasons.py --dry-run            print the report, write and ship nothing
#
##########################################################################################################################
import argparse
import json
import os
import pwd
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime

import MySQLdb
import MySQLdb.cursors

dbhost = "hallddb.jlab.org"
dbuser = "mcuser"
dbname = "gluex_mc"

runner_name = pwd.getpwuid(os.getuid())[0]
LOGS_DEST = runner_name + "@ifarm2401:/group/halld/www/halldweb-rh9/html/REQUESTEDMC_LOGS/"
QUERY_ATTRS = ["ClusterId", "ProcId", "JobStatus", "HoldReason", "HoldReasonCode", "HoldReasonSubCode",
               "Owner", "Cmd", "Args", "Iwd", "EnteredCurrentStatus"]
JOB_STATUS = {1: "Idle", 2: "Running", 3: "Removed", 4: "Completed", 5: "Held", 6: "Transferring", 7: "Suspended"}
TIME_FMT = "%Y-%m-%d %H:%M"
MAX_EXPLICIT_CLUSTERS = 200  # above this the condor_q constraint becomes a ClusterId range


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


def run_cmd(args, timeout=None):
    """Returns (returncode, stdout, stderr); returncode -1 on timeout/launch failure."""
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, universal_newlines=True)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "timeout after %ss" % timeout
    except OSError as e:
        return -1, "", str(e)


######################################################### DATABASE #########################################################

def fetch_attempts(cur, any_host, since, until):
    sql = ("SELECT a.ID, a.Job_ID, j.Project_ID, a.BatchJobID, a.SubmitHost, a.Status, a.Start_Time "
           "FROM Attempts a JOIN Jobs j ON j.ID = a.Job_ID "
           "WHERE a.BatchSystem = 'OSG' AND a.BatchJobID IS NOT NULL AND a.Status = '5'")
    params = []
    # held attempts linger indefinitely, so (like the Dashboard KPI) only those created in the window count
    if since:
        sql += " AND a.Creation_Time >= %s"
        params.append(since)
    if until:
        sql += " AND a.Creation_Time < %s"
        params.append(until)
    if not any_host:
        names = sorted({socket.gethostname(), socket.gethostname().split(".")[0], socket.getfqdn()})
        sql += " AND a.SubmitHost IN (" + ",".join(["%s"] * len(names)) + ")"
        params += names
    sql += " ORDER BY a.ID DESC"
    cur.execute(sql, params)
    return cur.fetchall()


########################################################## CONDOR ##########################################################

def parse_bid(bid):
    """BatchJobID -> (cluster, proc or None); None if unparseable."""
    try:
        parts = str(bid).strip().split(".")
        return int(parts[0]), (int(parts[1]) if len(parts) > 1 and parts[1] != "" else None)
    except (ValueError, TypeError):
        return None


def condor_q_ads(attempts, timeout):
    """attempt BatchJobID -> condor_q ad, from one bulk query (jobs that already left the queue are simply absent)."""
    clusters = sorted(set(p[0] for p in (parse_bid(a["BatchJobID"]) for a in attempts) if p is not None))
    if not clusters:
        return {}
    if len(clusters) <= MAX_EXPLICIT_CLUSTERS:
        constraint = " || ".join("ClusterId == %d" % c for c in clusters)
    else:
        constraint = "ClusterId >= %d && ClusterId <= %d" % (clusters[0], clusters[-1])
    args = ["condor_q", "-json", "-attributes", ",".join(QUERY_ATTRS), "-constraint", constraint]
    rc, out, err = run_cmd(args, timeout)
    if rc != 0:
        raise RuntimeError("condor_q failed (rc=%s): %s" % (rc, err.strip()[:500]))
    by_id = {}
    for ad in (json.loads(out.strip()) if out.strip() else []):
        c, p = ad.get("ClusterId"), ad.get("ProcId") or 0
        if c is not None:
            by_id["%d.%d" % (c, p)] = ad
    return by_id


def lookup_ad(by_id, bid):
    parsed = parse_bid(bid)
    if parsed is None:
        return None
    c, p = parsed
    return by_id.get("%d.%d" % (c, p if p is not None else 0))


########################################################### REPORT #########################################################

def format_entry(a, ad):
    lines = ["P%s_J%s_A%s  batch=%s  db_status=%s  submit=%s" %
             (a["Project_ID"], a["Job_ID"], a["ID"], a["BatchJobID"], a["Status"], a["SubmitHost"])]
    if ad is None:
        lines.append("  not in condor_q: already left the queue")
        return "\n".join(lines)
    status = JOB_STATUS.get(ad.get("JobStatus"), "status %s" % ad.get("JobStatus"))
    lines.append("  condor status: %s" % status)
    if ad.get("JobStatus") == 5:
        lines.append("  hold reason: %s (code %s.%s)" % (ad.get("HoldReason") or "?", ad.get("HoldReasonCode"), ad.get("HoldReasonSubCode")))
    cmd = ad.get("Cmd") or ""
    args_ = ad.get("Args") or ""
    lines.append("  cmd: %s %s" % (cmd, args_))
    if ad.get("Iwd"):
        lines.append("  iwd: %s" % ad["Iwd"])
    return "\n".join(lines)


def write_result(json_path, **result):
    if not json_path:
        return
    tmp = json_path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(result, fh, default=str)
    os.replace(tmp, json_path)


def parse_time(s):
    try:
        return datetime.strptime(s, TIME_FMT)
    except ValueError:
        raise argparse.ArgumentTypeError("expected \"YYYY-MM-DD HH:MM\" (JLab local time), got %r" % s)


def default_name(tag):
    if tag:
        return tag + "_held.txt"
    return "held_" + time.strftime("%Y%m%d-%H%M") + ".txt"


########################################################### MAIN ###########################################################

def main():
    ap = argparse.ArgumentParser(description="Report condor_q's JobStatus/HoldReason for every held attempt.")
    ap.add_argument("--any-host", action="store_true",
                     help="include attempts submitted from other hosts (their jobs are not in this schedd's queue)")
    ap.add_argument("--since", type=parse_time, help="only held attempts created at/after this, \"YYYY-MM-DD HH:MM\"")
    ap.add_argument("--until", type=parse_time, help="only held attempts created before this, \"YYYY-MM-DD HH:MM\"")
    ap.add_argument("--out", help="destination text file (default ./<tag>_held.txt)")
    ap.add_argument("--dry-run", action="store_true", help="print the report, write and ship nothing")
    ap.add_argument("--send-to", default=LOGS_DEST, help="scp destination for the report (default %s)" % LOGS_DEST)
    ap.add_argument("--no-send", action="store_true", help="keep the report local, do not scp it")
    ap.add_argument("--tag", help="prefix for the default file name (e.g. R42)")
    ap.add_argument("--result-json", help="write a JSON summary (counts, path, remote path) here on success")
    args = ap.parse_args()
    if args.since and args.until and args.since >= args.until:
        sys.exit("--since must be before --until")

    cnx = MySQLdb.connect(host=dbhost, user=dbuser, db=dbname)
    cur = cnx.cursor(MySQLdb.cursors.DictCursor)
    attempts = fetch_attempts(cur, args.any_host, args.since, args.until)
    cnx.close()
    held = len(attempts)
    window = ""
    if args.since or args.until:
        window = ", created %s .. %s" % (args.since.strftime(TIME_FMT) if args.since else "start",
                                         args.until.strftime(TIME_FMT) if args.until else "now")
    log("%d held attempts%s%s" % (held, "" if args.any_host else " on " + socket.gethostname(), window))
    if not attempts:
        write_result(args.result_json, attempts=0, running=0, held=0, found=0, missing=0)
        return

    if shutil.which("condor_q") is None:
        sys.exit("condor_q not found: run this on the submit host")
    ads = condor_q_ads(attempts, 300)

    found = sum(1 for a in attempts if lookup_ad(ads, a["BatchJobID"]) is not None)
    missing = held - found
    header = ("%d held attempts%s as of %s: %d found in condor_q, %d no longer queued\n"
               % (held, window, time.strftime("%Y-%m-%d %H:%M:%S"), found, missing))
    entries = [format_entry(a, lookup_ad(ads, a["BatchJobID"])) for a in attempts]
    report = header + "\n" + "\n\n".join(entries) + "\n"

    if args.dry_run:
        print(report)
        log("dry run: nothing written")
        return

    out_path = args.out or default_name(args.tag)
    with open(out_path, "w") as fh:
        fh.write(report)
    log("report: %s" % os.path.abspath(out_path))

    sent_to = None
    if not args.no_send:
        rc, _, err = run_cmd(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", out_path, args.send_to], 300)
        if rc != 0:
            sys.exit("scp to %s failed (rc=%s): %s" % (args.send_to, rc, err.strip()[:500]))
        sent_to = args.send_to + os.path.basename(out_path) if args.send_to.endswith(("/", ":")) else args.send_to
        log("sent to %s" % sent_to)
    write_result(args.result_json, attempts=held, running=0, held=held, found=found, missing=missing,
                 path=os.path.abspath(out_path), sent_to=sent_to)


if __name__ == "__main__":
    main()

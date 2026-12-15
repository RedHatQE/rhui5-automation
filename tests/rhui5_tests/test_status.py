""" Test case for the RHUI status command"""

# To skip the upload of an entitlement certificate and the registration of a CDS --
# because you want to save time and do this beforehand -- run:
# export RHUISKIPSETUP=1
# in your shell before running this script.
# The cleanup will be skipped, too, so you ought to clean up eventually.

import logging
from os import getenv
from os.path import basename
import time

import json
import nose
from stitches.expect import Expect
import yaml

from rhui5_tests_lib.cfg import Config, RHUI_ROOT
from rhui5_tests_lib.conmgr import ConMgr
from rhui5_tests_lib.helpers import Helpers
from rhui5_tests_lib.rhuimanager import RHUIManager
from rhui5_tests_lib.rhuimanager_cmdline import RHUIManagerCLI
from rhui5_tests_lib.rhuimanager_cmdline_instance import RHUIManagerCLIInstance
from rhui5_tests_lib.util import Util

logging.basicConfig(level=logging.DEBUG)

# error bits
OK = 0
REPO_SYNC_ERROR = 1
CDS_EMERG_WARN = 2
FRESHNESS_CDN_UNREACHABLE = 8
FRESHNESS_MISCONFIGURED = 16
CERT_WARN = 32
CERT_ERROR = 64
SERVICE_ERROR = 128

RHUA = ConMgr.connect()
HA_HOSTNAME = ConMgr.get_lb_hostname()
HAPROXY = ConMgr.connect(HA_HOSTNAME)
CDS_HOSTNAME = ConMgr.get_cds_hostnames()[0]
CDS = ConMgr.connect(CDS_HOSTNAME)

CMD = "rhua rhui-manager status --code"
TIMEOUT = 60

FRESH_CMD = f"{CMD} --freshness"
VERBOSE_CMD = CMD.replace(" --code", "")

MACH_READ_CMD = "rhua rhui-manager status --repo_json"
MACH_READ_FILE = "/tmp/repo_status.json"

SSL_CERT = f"{RHUI_ROOT}/cds-config/ssl/{HA_HOSTNAME}.crt"

class TestRhuiManagerStatus():
    """class for the rhui-manager status tests """
    def __init__(self):
        with open("/etc/rhui5_tests/tested_repos.yaml", encoding="utf-8") as configfile:
            doc = yaml.safe_load(configfile)
            self.good_repo = doc["status_repos"]["good"]
            self.bad_repo = doc["status_repos"]["bad"]
            self.custom_repo = "Cus"

    @staticmethod
    def setup_class():
        """announce the beginning of the test run"""
        print(f"*** Running {basename(__file__)}: ***")

    @staticmethod
    def test_00_rhui_init():
        """log in to RHUI and upload a certificate"""
        if not getenv("RHUISKIPSETUP"):
            RHUIManager.initial_run(RHUA)
            RHUIManagerCLI.cert_upload(RHUA)

    @staticmethod
    def test_01_status():
        """run the status command on the clean RHUA"""
        expected_exit_code = OK
        Expect.expect_retval(RHUA, CMD, expected_exit_code, TIMEOUT)
        # also check the certs in the output
        expected_cert_reports = ["Entitlement CA", "RHUA Pulp"]
        if Helpers.check_service(CDS, "rhui_cds"):
            expected_cert_reports.append("SSL certificate")
        _, stdout, _ = RHUA.exec_command(VERBOSE_CMD)
        output_list = stdout.read().decode().splitlines()
        cert_info_lines = [Util.uncolorify(ln) for ln in output_list if "expiration date" in ln]
        cert_reports = [" ".join(crt.split()[:2]) for crt in cert_info_lines]
        cert_expiration_state_set = {status.split()[-1] for status in cert_info_lines}
        nose.tools.eq_(cert_reports, expected_cert_reports)
        nose.tools.eq_(cert_expiration_state_set, {"OK"})

    def test_02_add_repos(self):
        """add the good test repo and the custom repo"""
        RHUIManagerCLI.repo_add_by_repo(RHUA, [self.good_repo])
        RHUIManagerCLI.repo_create_custom(RHUA, self.custom_repo)

    def test_03_status(self):
        """run the status command with the unsynced repo and the custom repo"""
        expected_exit_code = OK
        Expect.expect_retval(RHUA, CMD, expected_exit_code, TIMEOUT)
        # also check the freshness at this point, expect "misconfiguration"
        expected_exit_code = FRESHNESS_MISCONFIGURED
        Expect.expect_retval(RHUA, FRESH_CMD, expected_exit_code, TIMEOUT)
        # and now the custom repo
        _, stdout, _ = RHUA.exec_command(VERBOSE_CMD)
        output_list = stdout.read().decode().splitlines()
        status_list = [Util.uncolorify(ln) for ln in output_list if ln.startswith(self.custom_repo)]
        nose.tools.ok_(status_list, msg="The status of the custom repo wasn't reported.")
        status = status_list[0].split(". ")[-1]
        nose.tools.eq_(status, "Custom, uploaded locally")

    @staticmethod
    def test_04_add_cds_hap():
        """add a CDS node and an HAProxy Load-Balancer"""
        if not getenv("RHUISKIPSETUP"):
            RHUIManagerCLIInstance.add(RHUA, "cds", unsafe=True)
            RHUIManagerCLIInstance.add(RHUA, "haproxy", unsafe=True)

    @staticmethod
    def test_05_status():
        """run the status command with the added CDS and Load-Balancer"""
        expected_exit_code = OK
        Expect.expect_retval(RHUA, CMD, expected_exit_code, TIMEOUT)

    def test_06_sync_check_good_repo(self):
        """sync the good repo and expect a good status"""
        RHUIManagerCLI.repo_sync(RHUA, self.good_repo)
        expected_exit_code = OK
        Expect.expect_retval(RHUA, CMD, expected_exit_code, TIMEOUT)
        # also check the freshness at this point, expect success
        Expect.expect_retval(RHUA, FRESH_CMD, expected_exit_code, TIMEOUT)

    def test_07_add_sync_check_bad_repo(self):
        """add and sync the bad repo and expect a bad status"""
        RHUIManagerCLI.repo_add_by_repo(RHUA, [self.bad_repo])
        RHUIManagerCLI.repo_sync(RHUA, self.bad_repo, False)
        expected_exit_code = REPO_SYNC_ERROR
        Expect.expect_retval(RHUA, CMD, expected_exit_code, TIMEOUT)
        # also check the freshness at this point, expect "CDN unreachable" and "misconfiguration"
        expected_exit_code = FRESHNESS_CDN_UNREACHABLE + FRESHNESS_MISCONFIGURED
        Expect.expect_retval(RHUA, FRESH_CMD, expected_exit_code, TIMEOUT)

    @staticmethod
    def test_08_check_expiration():
        """change the expiration threshold and expect another bad status"""
        Config.set_rhui_tools_conf(RHUA, "rhui", "expiration_warning", "36525")
        expected_exit_code = REPO_SYNC_ERROR + CERT_WARN
        Expect.expect_retval(RHUA, CMD, expected_exit_code, TIMEOUT)

    @staticmethod
    def test_09_check_broken_external_service():
        """turn off the haproxy service, check status, and expect yet another bad status"""
        Expect.expect_retval(HAPROXY, "ha systemctl stop haproxy")
        expected_exit_code = REPO_SYNC_ERROR + CERT_WARN + SERVICE_ERROR
        Expect.expect_retval(RHUA, CMD, expected_exit_code, TIMEOUT)

    def test_10_repo_status_json(self):
        """generate a machine-readable file with repo states and check it"""
        # for RHBZ#2079391
        Expect.expect_retval(RHUA, f"{MACH_READ_CMD} {MACH_READ_FILE}")
        _, stdout, _ = RHUA.exec_command(f"rhua cat {MACH_READ_FILE}")
        repo_states = json.load(stdout)
        # are all test repos present?
        actual_repo_ids = [repo["id"] for repo in repo_states]
        actual_repo_ids.sort()
        expected_repo_ids = [self.custom_repo, self.good_repo, self.bad_repo]
        expected_repo_ids.sort()
        nose.tools.eq_(actual_repo_ids, expected_repo_ids)
        # split the output
        if actual_repo_ids[1] == self.good_repo:
            actually_custom_repo, actually_good_repo, actually_bad_repo = repo_states
        else:
            actually_custom_repo, actually_bad_repo, actually_good_repo = repo_states
        # check the good repo
        nose.tools.ok_(not actually_good_repo["last_sync_exception"])
        nose.tools.ok_(not actually_good_repo["last_sync_traceback"])
        nose.tools.ok_(actually_good_repo["last_sync_date"])
        nose.tools.ok_(actually_good_repo["repo_published"])
        nose.tools.eq_(actually_good_repo["group"], "redhat")
        # check the bad repo
        nose.tools.ok_("404" in actually_bad_repo["last_sync_exception"],
                       msg=actually_bad_repo["last_sync_exception"])
        nose.tools.ok_("raise" in actually_bad_repo["last_sync_traceback"],
                       msg=actually_bad_repo["last_sync_traceback"])
        nose.tools.ok_(actually_bad_repo["last_sync_date"])
        nose.tools.ok_(actually_bad_repo["repo_published"])
        nose.tools.eq_(actually_bad_repo["group"], "redhat")
        # check the custom repo
        nose.tools.eq_(actually_custom_repo["group"], "custom")

    def test_11_check_broken_ssl_cert(self):
        """remove the SSL cert from the CDS, check status, and expect yet another bad status"""
        Expect.expect_retval(CDS, f"mv {SSL_CERT} /tmp")
        expected_exit_code = REPO_SYNC_ERROR + CDS_EMERG_WARN + CERT_WARN + SERVICE_ERROR
        Expect.expect_retval(RHUA, CMD, expected_exit_code, TIMEOUT)

    def test_12_check_expired_ssl_cert(self):
        """use an expired SSL cert on the CDS, check status, and expect yet another bad status"""
        # fetch the expired entitlement cert from the RHUA
        _, stdout, _ = RHUA.exec_command("cat /var/lib/rhui/root/test_files/rhcert_expired.pem")
        cert_data = stdout.read().decode()
        stdin, _, _ = CDS.exec_command(f"cat > {SSL_CERT}")
        stdin.write(cert_data)
        stdin.close()
        expected_exit_code = REPO_SYNC_ERROR + CERT_WARN + CERT_ERROR + SERVICE_ERROR
        Expect.expect_retval(RHUA, CMD, expected_exit_code, TIMEOUT)

    def test_13_check_broken_pulp_worker_service(self):
        """fix the environment but turn off a Pulp worker, expect a service error"""
        # for RHBZ#2174633
        Expect.expect_retval(HAPROXY, "ha systemctl start haproxy")
        RHUIManagerCLI.repo_delete(RHUA, self.bad_repo)
        Config.restore_rhui_tools_conf(RHUA)
        Expect.expect_retval(CDS, f"mv -f /tmp/{basename(SSL_CERT)} {SSL_CERT}")
        Expect.expect_retval(RHUA, "rhua systemctl stop pulpcore-worker@2")
        expected_exit_code = SERVICE_ERROR
        Expect.expect_retval(RHUA, CMD, expected_exit_code, TIMEOUT)

    @staticmethod
    def test_14_check_output_with___code():
        """restart everything, check if the output is only the return code when --code is used"""
        # this test also checks if rhui-services-restart (re)starts a worker which is down
        Expect.expect_retval(RHUA, "rhua rhui-services-restart", timeout=60)
        time.sleep(20)
        _, stdout, _ = RHUA.exec_command(CMD)
        output = stdout.read().decode().splitlines()
        nose.tools.eq_(len(output), 1)
        nose.tools.eq_(output[0], str(OK))

    @staticmethod
    def test_15_logrotate_status():
        """check if the directory for the logrotate status is preserved after restarts"""
        test_file = "/var/lib/logrotate/foo"
        Expect.expect_retval(CDS, f"cds touch {test_file}")
        Expect.expect_retval(HAPROXY, f"ha touch {test_file}")
        Expect.expect_retval(CDS, "systemctl restart rhui_cds")
        Expect.expect_retval(HAPROXY, "systemctl restart rhui_haproxy")
        time.sleep(10)
        # rm will fail if the file doesn't exist anymore, and clean it up otherwise
        Expect.expect_retval(CDS, f"cds rm {test_file}")
        Expect.expect_retval(HAPROXY, f"ha rm {test_file}")

    def test_99_cleanup(self):
        """clean up"""
        Expect.expect_retval(RHUA, f"rhua rm -f {MACH_READ_FILE}")
        RHUIManagerCLI.repo_delete(RHUA, self.custom_repo)
        RHUIManagerCLI.repo_delete(RHUA, self.good_repo)
        if not getenv("RHUISKIPSETUP"):
            RHUIManager.remove_rh_certs(RHUA)
            RHUIManagerCLIInstance.delete(RHUA, "haproxy", force=True)
            RHUIManagerCLIInstance.delete(RHUA, "cds", force=True)
            ConMgr.remove_ssh_keys(RHUA)

    @staticmethod
    def teardown_class():
        """announce the end of the test run"""
        print(f"*** Finished running {basename(__file__)}. ***")

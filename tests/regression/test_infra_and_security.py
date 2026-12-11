# tests/regression/test_infra_and_security.py - Bộ test hồi quy cấu hình hạ tầng, bảo mật (F1, F2, S1-S4, O2, O3, 4.2) và monitoring 4 VM

import json
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent


class InfraAndSecurityRegressionTests(unittest.TestCase):

    def test_f1_web_has_no_django_channels_or_dead_consumer_files(self):
        web_dir = ROOT_DIR / "services" / "web"
        req_text = (web_dir / "requirements.txt").read_text(encoding="utf-8").lower()
        self.assertNotIn("channels", req_text)

        for app in ("chat", "notifications", "posts"):
            self.assertFalse((web_dir / app / "consumers.py").exists())
            self.assertFalse((web_dir / app / "routing.py").exists())

        for py_file in web_dir.rglob("*.py"):
            rel = py_file.relative_to(web_dir).as_posix()
            if rel.startswith(("staticfiles/", ".venv/", "venv/")) or rel.endswith("tests.py"):
                continue
            src = py_file.read_text(encoding="utf-8")
            self.assertNotRegex(src, r"^\s*(from|import)\s+channels\b", msg=f"Unexpected channels import in {rel}")

    def test_f2_realtime_and_client_deduplicate_messages(self):
        hub_src = (ROOT_DIR / "services" / "realtime" / "realtime_service" / "ws_hub.py").read_text(encoding="utf-8")
        self.assertIn('"_origin": self.origin_id', hub_src)
        self.assertIn("origin == self.origin_id", hub_src)

        chat_js = (ROOT_DIR / "services" / "web" / "static" / "js" / "chat.js").read_text(encoding="utf-8")
        self.assertIn("renderedMessageIds", chat_js)

    def test_s1_chat_js_avoids_innerhtml_and_realtime_validates_image_url(self):
        chat_js = (ROOT_DIR / "services" / "web" / "static" / "js" / "chat.js").read_text(encoding="utf-8")
        # Hàm dựng bong bóng chat phải dùng createElement/textContent thay cho innerHTML chứa URL/nội dung người dùng
        self.assertIn("document.createElement", chat_js)
        self.assertNotIn('src="${', chat_js)

        rt_main = (ROOT_DIR / "services" / "realtime" / "realtime_service" / "main.py").read_text(encoding="utf-8")
        self.assertIn("res.cloudinary.com", rt_main)

    def test_s2_s3_s4_postgres_redis_kafka_hardening_in_infra_scripts(self):
        vm3 = (ROOT_DIR / "infra" / "setup-vm3.sh").read_text(encoding="utf-8")
        self.assertIn("CREATE SCHEMA IF NOT EXISTS recsys", vm3)
        self.assertIn("REVOKE CREATE ON SCHEMA public", vm3)
        self.assertIn("REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public", vm3)
        self.assertIn("GRANT SELECT (id, title, artist_id, status) ON public.music_song", vm3)
        self.assertIn("GRANT SELECT (id, username) ON public.accounts_user", vm3)
        self.assertIn("host    all             postgres        0.0.0.0/0               reject", vm3)
        self.assertIn("POSTGRES_ADMIN_PASSWORD phải khác", vm3)
        self.assertIn("setup_docker_firewall", vm3)

        vm4 = (ROOT_DIR / "infra" / "setup-vm4.sh").read_text(encoding="utf-8")
        self.assertIn('KAFKA_AUTO_CREATE_TOPICS_ENABLE: "false"', vm4)
        self.assertIn('"$KAFKA_PARTITIONS" -lt 3', vm4)
        self.assertIn("setup_docker_firewall", vm4)

    def test_o2_o3_backup_restore_and_k3s_hardening(self):
        vm1 = (ROOT_DIR / "infra" / "setup-vm1.sh").read_text(encoding="utf-8")
        self.assertIn('INSTALL_K3S_VERSION="$K3S_VERSION"', vm1)
        self.assertIn("--write-kubeconfig-mode 600", vm1)
        self.assertNotRegex(vm1, r"^\s*ufw allow 6443/tcp\s*$")
        self.assertIn("K3S_ADMIN_IPS", vm1)

        backup_sh = (ROOT_DIR / "infra" / "backup-postgres.sh").read_text(encoding="utf-8")
        restore_sh = (ROOT_DIR / "infra" / "restore-postgres.sh").read_text(encoding="utf-8")
        self.assertIn("pg_dump -U postgres -Fc -Z 6", backup_sh)
        self.assertIn("pg_restore -l", backup_sh)
        self.assertIn("--allow-production", restore_sh)
        self.assertIn("playmood_restore_test", restore_sh)

        for sh_file in (ROOT_DIR / "infra").rglob("*.sh"):
            self.assertNotIn(b"\r\n", sh_file.read_bytes(), msg=f"CRLF detected in {sh_file}")

    def test_k3s_deployments_have_security_context_and_pdb(self):
        for svc in ("web", "realtime"):
            dep = (ROOT_DIR / "k3s" / svc / "deployment.yaml").read_text(encoding="utf-8")
            self.assertIn("runAsNonRoot: true", dep)
            self.assertIn("allowPrivilegeEscalation: false", dep)
            self.assertIn("automountServiceAccountToken: false", dep)
            self.assertIn("startupProbe:", dep)

            pdb = (ROOT_DIR / "k3s" / svc / "pdb.yaml").read_text(encoding="utf-8")
            self.assertIn("kind: PodDisruptionBudget", pdb)
            self.assertIn("minAvailable: 1", pdb)

    def test_monitoring_stack_configs_present_and_valid(self):
        mon = ROOT_DIR / "infra" / "monitoring"
        self.assertTrue((mon / "docker-compose.yml").exists())
        self.assertTrue((mon / "prometheus" / "prometheus.yml.tmpl").exists())
        self.assertTrue((mon / "prometheus" / "alerts.yml").exists())
        self.assertTrue((mon / "loki" / "loki-config.yml").exists())
        self.assertTrue((mon / "promtail" / "promtail-config.yml.tmpl").exists())

        dashboard_path = mon / "grafana" / "dashboards" / "playmood-overview.json"
        dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
        self.assertIn("panels", dashboard)
        self.assertGreaterEqual(len(dashboard["panels"]), 4)

    def test_spa_router_player_and_toast_security_hardening(self):
        web_dir = ROOT_DIR / "services" / "web"
        router_js = (web_dir / "static" / "js" / "router.js").read_text(encoding="utf-8")
        self.assertIn("__pmRouterInitialized", router_js)
        self.assertIn("stripAssetHash", router_js)
        for shell_name in ('"chat.js"', '"friend_activity.js"', '"custom_select.js"', '"player.js"', '"router.js"'):
            self.assertIn(shell_name, router_js)
        for route_prefix in ('"/feed/"', '"/chat/"', '"/album/"'):
            self.assertIn(route_prefix, router_js)

        player_js = (web_dir / "static" / "js" / "player.js").read_text(encoding="utf-8")
        self.assertIn("__pmPlayerInitialized", player_js)
        self.assertIn("_playToken", player_js)
        self.assertIn("globalAudio.addEventListener('pause'", player_js)

        main_js = (web_dir / "static" / "js" / "main.js").read_text(encoding="utf-8")
        self.assertIn("__pmMainInitialized", main_js)
        self.assertNotIn("toastBody.innerHTML", main_js)
        self.assertNotIn("isHtml", main_js)

        artist_profile = (web_dir / "templates" / "profile" / "artist_profile.html").read_text(encoding="utf-8")
        self.assertEqual(artist_profile.count("js/main.js"), 1)

        # Đợt 1 checks
        search_results = (web_dir / "templates" / "search" / "search_results.html").read_text(encoding="utf-8")
        self.assertIn("js/main.js", search_results)
        self.assertLess(search_results.index("js/main.js"), search_results.index("js/search.js"))

        player_bar = (web_dir / "templates" / "includes" / "player_bar.html").read_text(encoding="utf-8")
        self.assertIn("js/custom_select.js", player_bar)
        for artist_tpl in ("artist_upload.html", "artist_manage_songs.html"):
            content = (web_dir / "templates" / "profile" / artist_tpl).read_text(encoding="utf-8")
            self.assertNotIn("js/custom_select.js", content)

        self.assertIn("window.__pmExecutingPageScript=true", router_js)
        self.assertIn("e.metaKey || e.ctrlKey || e.shiftKey || e.altKey", router_js)
        self.assertIn('link[data-pm-page-css="1"]', router_js)

        self.assertIn("forceRestart = false", player_js)
        self.assertIn("window.playSong(songs[0].id, null, false, true)", player_js)
        self.assertIn("window.escapeHtml = function", main_js)
        self.assertIn("window.playSong(firstSongId, null, false, true)", main_js)

        feeling_js = (web_dir / "static" / "js" / "feeling.js").read_text(encoding="utf-8")
        self.assertIn("pmFeelingBound", feeling_js)
        tag_friends_js = (web_dir / "static" / "js" / "tag_friends.js").read_text(encoding="utf-8")
        self.assertIn("pmTagBound", tag_friends_js)

        top_header_js = (web_dir / "static" / "js" / "top_header.js").read_text(encoding="utf-8")
        self.assertIn("data-search-nav", top_header_js)
        self.assertIn("data-search-action", top_header_js)

        friend_activity_js = (web_dir / "static" / "js" / "friend_activity.js").read_text(encoding="utf-8")
        self.assertNotIn('onclick="if(window.openChat)', friend_activity_js)
        self.assertIn("data-friend-name", friend_activity_js)


if __name__ == "__main__":
    unittest.main()

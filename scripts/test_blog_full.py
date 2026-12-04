#!/usr/bin/env python3
"""
test_blog_full.py
Verification suite for Toi Yêu Yuri Online Judge (TYYOJ) Blog & Editorial subsystem:
  - Bilingual seeded blog feed & detail endpoints (?lang=vi / ?lang=en)
  - User-facing POST /api/v2/blog authorization, auto-author fallback, and privilege boundaries
  - Admin Studio CRUD (explicit slugs, tags, og_image SSRF blocking)
  - Scheduled publishing (publish_after) & private post (is_public) visibility gating
  - Search (?q=), tag (?tag=), and global feed (?global_only=true) filtering
  - Tag CRUD (/api/v2/blog-tags & /api/v2/admin/blog-tags)
  - Blog comment creation, listing, and deletion
  - XSS / script-injection rejection (400 Bad Request) across title, summary, content, comments
  - Cleanup & live frontend route bundle verification.
"""

from datetime import datetime, timedelta, timezone
import json
import re
import time

from test_common import (
    BASE_URL,
    api_json,
    http_raw,
    login,
    print_fail,
    print_pass,
    register_temp_user,
)

ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "admin"
SUFFIX = str(int(time.time()) % 100000)


def main() -> None:
    print("==========================================================")
    print("  TYYOJ Full Blog Subsystem Verification Suite           ")
    print("==========================================================")

    admin_token = login(ADMIN_USERNAME, ADMIN_PASSWORD)
    print_pass(f"Authenticated admin '{ADMIN_USERNAME}'")

    # Isolated users: author_user gets create_blog_post, reader_user has default perms
    author_user = f"blogauthor_{SUFFIX}"
    author_pwd = f"BlogTest!{SUFFIX}Aa"
    register_temp_user(author_user, author_pwd, email=f"{author_user}@tyyoj.org")
    author_token = login(author_user, author_pwd)

    reader_user = f"blogreader_{SUFFIX}"
    reader_pwd = f"BlogRead!{SUFFIX}Aa"
    register_temp_user(reader_user, reader_pwd, email=f"{reader_user}@tyyoj.org")
    reader_token = login(reader_user, reader_pwd)
    print_pass(f"Registered test users '{author_user}' and '{reader_user}'")

    created_blog_slugs: list[str] = []
    created_tag_names: list[str] = []

    # ------------------------------------------------------------------
    # 1. Seeded bilingual welcome-to-tyyoj post checks
    # ------------------------------------------------------------------
    print("\n--- [1/9] Bilingual blog endpoints (welcome-to-tyyoj) ---")
    list_en = api_json("/blog?lang=en", expected_status=200)
    posts_en = list_en.get("data", [])
    assert isinstance(posts_en, list), f"Expected list in GET /blog, got {type(posts_en)}"
    welc_en = next((b for b in posts_en if b.get("slug") == "welcome-to-tyyoj"), None)
    assert welc_en is not None, "welcome-to-tyyoj missing from GET /api/v2/blog?lang=en"
    assert welc_en.get("is_sticky") is True, f"welcome-to-tyyoj not sticky: {welc_en}"
    assert welc_en.get("is_global") is True, f"welcome-to-tyyoj not global: {welc_en}"
    assert welc_en.get("title") == "Welcome to Toi Yêu Yuri Online Judge", welc_en

    detail_vi = api_json("/blog/welcome-to-tyyoj?lang=vi", expected_status=200)
    welc_vi = detail_vi.get("data", {})
    assert welc_vi.get("title") == "Chào Mừng Đến Với Toi Yêu Yuri Online Judge", welc_vi
    assert welc_vi.get("is_sticky") is True and welc_vi.get("is_global") is True
    print_pass("welcome-to-tyyoj verified sticky, global, and bilingual (en/vi)")

    # ------------------------------------------------------------------
    # 2. User-facing POST /api/v2/blog permissions & auto-author fallback
    # ------------------------------------------------------------------
    print("\n--- [2/9] POST /api/v2/blog authorization & defaults ---")
    unauth_payload = {
        "title": f"Blocked User Post {SUFFIX}",
        "summary": "Should be rejected",
        "content": "Unauthorized body",
    }
    api_json("/blog", method="POST", data=unauth_payload, expected_status=401)
    api_json("/blog", method="POST", data=unauth_payload, token=reader_token, expected_status=403)
    print_pass("Anonymous (401) and non-permitted user (403) rejected on POST /api/v2/blog")

    api_json(
        f"/admin/user/{author_user}/permissions",
        method="POST",
        data={"permissions": ["create_blog_post"]},
        token=admin_token,
        expected_status=200,
    )
    print_pass(f"Granted create_blog_post to '{author_user}'")

    # Reject privilege escalation for non-staff trying to set is_global or is_sticky
    api_json(
        "/blog",
        method="POST",
        data={**unauth_payload, "is_global": True},
        token=author_token,
        expected_status=403,
    )
    api_json(
        "/blog",
        method="POST",
        data={**unauth_payload, "is_sticky": True},
        token=author_token,
        expected_status=403,
    )
    print_pass("Non-staff rejected with 403 when attempting is_global / is_sticky")

    user_tag = f"user-tag-{SUFFIX}"
    created_tag_names.append(user_tag)
    post_payload = {
        "title": f"Algorithm Editorial {SUFFIX}",
        "summary": "Concise walkthrough for segment trees and binary lifting.",
        "content": "Full editorial body with $O(N \\log N)$ proof.",
        "tags": [user_tag],
    }
    resp_user_create = api_json(
        "/blog", method="POST", data=post_payload, token=author_token, expected_status=201
    )
    user_post = resp_user_create.get("data", {})
    user_post_slug = user_post.get("slug", "")
    assert user_post_slug, f"Missing slug in created post: {resp_user_create}"
    created_blog_slugs.append(user_post_slug)

    assert any(
        a.get("username") == author_user for a in user_post.get("authors", [])
    ), f"Caller '{author_user}' missing from default authors: {user_post.get('authors')}"
    assert user_post.get("summary") == post_payload["summary"]
    assert user_post.get("content") == post_payload["content"]
    assert any(t.get("slug") == user_tag for t in user_post.get("tags", [])), user_post.get("tags")
    print_pass(f"POST /api/v2/blog created '{user_post_slug}' with default author & tag")

    # ------------------------------------------------------------------
    # 3. Admin Studio CRUD & og_image SSRF validation
    # ------------------------------------------------------------------
    print("\n--- [3/9] Admin Studio CRUD & SSRF checks ---")
    admin_tag = f"admin-tag-{SUFFIX}"
    created_tag_names.append(admin_tag)
    admin_slug = f"admin-blog-{SUFFIX}"

    admin_create = api_json(
        "/admin/blogs",
        method="POST",
        data={
            "title": f"Admin Announcement {SUFFIX}",
            "slug": admin_slug,
            "summary": "Platform update summary from Admin Studio.",
            "content": "Detailed announcement content.",
            "is_global": True,
            "is_sticky": False,
            "is_public": True,
            "tags": [admin_tag],
            "og_image": "/media/test-blog.webp",
        },
        token=admin_token,
        expected_status=201,
    ).get("data", {})
    assert admin_create.get("slug") == admin_slug
    created_blog_slugs.append(admin_slug)

    avatar_slug = f"admin-blog-avatar-{SUFFIX}"
    api_json(
        "/admin/blogs",
        method="POST",
        data={
            "title": f"Avatar OG Blog {SUFFIX}",
            "slug": avatar_slug,
            "content": "Valid local avatar og_image",
            "og_image": "/avatars/test-avatar.webp",
        },
        token=admin_token,
        expected_status=201,
    )
    created_blog_slugs.append(avatar_slug)

    https_slug = f"admin-blog-https-{SUFFIX}"
    api_json(
        "/admin/blogs",
        method="POST",
        data={
            "title": f"HTTPS OG Blog {SUFFIX}",
            "slug": https_slug,
            "content": "Valid external https og_image",
            "og_image": "https://example.com/og-banner.webp",
        },
        token=admin_token,
        expected_status=201,
    )
    created_blog_slugs.append(https_slug)

    for bad_url in (
        "http://127.0.0.1:8080/evil.png",
        "http://169.254.169.254/latest/meta-data",
        "javascript:alert(1)",
    ):
        api_json(
            "/admin/blogs",
            method="POST",
            data={
                "title": "SSRF Probe Post",
                "content": "Should reject",
                "og_image": bad_url,
            },
            token=admin_token,
            expected_status=400,
        )
    print_pass("Valid og_image accepted and SSRF og_image URLs rejected (400)")

    upd_tag = f"updated-tag-{SUFFIX}"
    created_tag_names.append(upd_tag)
    upd_id = admin_create.get("id")
    upd_resp = api_json(
        f"/admin/blogs/{upd_id}",
        method="PUT",
        data={
            "summary": f"Updated summary {SUFFIX}",
            "content": "Updated announcement content.",
            "is_global": True,
            "is_sticky": True,
            "tags": [admin_tag, upd_tag],
        },
        token=admin_token,
        expected_status=200,
    ).get("data", {})
    assert upd_resp.get("summary") == f"Updated summary {SUFFIX}"
    assert upd_resp.get("is_sticky") is True
    assert any(t.get("slug") == upd_tag for t in upd_resp.get("tags", []))
    print_pass(f"PUT /api/v2/admin/blogs/{upd_id} updated metadata, sticky flag, and tags")

    # ------------------------------------------------------------------
    # 4. Scheduled publish_after & private visibility gating
    # ------------------------------------------------------------------
    print("\n--- [4/9] Scheduled publishing & private visibility gating ---")
    future_iso = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    sched_slug = f"future-blog-{SUFFIX}"
    api_json(
        "/admin/blogs",
        method="POST",
        data={
            "title": f"Future Scheduled Post {SUFFIX}",
            "slug": sched_slug,
            "summary": "Scheduled for tomorrow",
            "content": "Hidden until publish_after arrives.",
            "publish_after": future_iso,
            "is_public": True,
            "authors": [author_user],
        },
        token=admin_token,
        expected_status=201,
    )
    created_blog_slugs.append(sched_slug)

    priv_slug = f"private-blog-{SUFFIX}"
    api_json(
        "/admin/blogs",
        method="POST",
        data={
            "title": f"Staff Private Draft {SUFFIX}",
            "slug": priv_slug,
            "summary": "Hidden draft",
            "content": "Only staff can see this.",
            "is_public": False,
        },
        token=admin_token,
        expected_status=201,
    )
    created_blog_slugs.append(priv_slug)

    anon_feed = api_json("/blog?lang=en", expected_status=200).get("data", [])
    reader_feed = api_json("/blog?lang=en", token=reader_token, expected_status=200).get("data", [])
    admin_feed = api_json("/blog?lang=en", token=admin_token, expected_status=200).get("data", [])
    author_feed = api_json("/blog?lang=en", token=author_token, expected_status=200).get("data", [])

    assert not any(b.get("slug") == sched_slug for b in anon_feed), "Scheduled post leaked to anon feed"
    assert not any(b.get("slug") == sched_slug for b in reader_feed), "Scheduled post leaked to reader feed"
    assert any(b.get("slug") == sched_slug for b in admin_feed), "Admin should see scheduled post"
    assert any(b.get("slug") == sched_slug for b in author_feed), "Co-author should see scheduled post"

    api_json(f"/blog/{sched_slug}", expected_status=404)
    api_json(f"/blog/{sched_slug}", token=reader_token, expected_status=404)
    api_json(f"/blog/{priv_slug}", token=author_token, expected_status=404)
    api_json(f"/blog/{sched_slug}", token=admin_token, expected_status=200)
    api_json(f"/blog/{sched_slug}", token=author_token, expected_status=200)
    print_pass("Scheduled & private post visibility strictly enforced for guests/readers vs staff/authors")

    # ------------------------------------------------------------------
    # 5. Global feed, tag filter & search query
    # ------------------------------------------------------------------
    print("\n--- [5/9] Global feed, tag & search filters ---")
    global_items = api_json("/blog?global_only=true&lang=en", expected_status=200).get("data", [])
    global_slugs = {b.get("slug") for b in global_items}
    assert "welcome-to-tyyoj" in global_slugs, global_slugs
    assert admin_slug in global_slugs, global_slugs

    tag_items = api_json(f"/blog?tag={user_tag}", expected_status=200).get("data", [])
    assert any(b.get("slug") == user_post_slug for b in tag_items), tag_items

    q_items = api_json(f"/blog?q=Algorithm%20Editorial%20{SUFFIX}", expected_status=200).get("data", [])
    assert any(b.get("slug") == user_post_slug for b in q_items), q_items
    print_pass("global_only, tag, and q search filters verified accurately")

    # ------------------------------------------------------------------
    # 6. Tags Admin API
    # ------------------------------------------------------------------
    print("\n--- [6/9] Blog Tags Admin API ---")
    tag_name = f"tag-via-admin-{SUFFIX}"
    tag_created = api_json(
        "/admin/blog-tags",
        method="POST",
        data={"name": tag_name, "name_vi": f"Thẻ {SUFFIX}"},
        token=admin_token,
        expected_status=201,
    ).get("data", {})
    tag_id = tag_created.get("id")
    assert tag_id, tag_created

    public_tags = api_json("/blog-tags", expected_status=200).get("data", [])
    assert any(t.get("id") == tag_id and t.get("name") == tag_name for t in public_tags)

    api_json(f"/admin/blog-tags/{tag_id}", method="DELETE", token=admin_token, expected_status=200)
    public_tags_after = api_json("/blog-tags", expected_status=200).get("data", [])
    assert not any(t.get("id") == tag_id for t in public_tags_after)
    print_pass(f"Created, listed, and deleted blog tag id={tag_id}")

    # ------------------------------------------------------------------
    # 7. Blog Comments (create, list, delete by author & staff)
    # ------------------------------------------------------------------
    print("\n--- [7/9] Blog comments ---")
    c1 = api_json(
        f"/blog/{user_post_slug}/comments",
        method="POST",
        data={"body": f"Helpful complexity breakdown! {SUFFIX}"},
        token=reader_token,
        expected_status=201,
    ).get("data", {})
    c1_id = c1.get("id")
    assert c1_id, c1

    detail_with_c1 = api_json(f"/blog/{user_post_slug}", expected_status=200).get("data", {})
    assert any(c.get("id") == c1_id for c in detail_with_c1.get("comments", []))

    list_c = api_json(f"/blog/{user_post_slug}/comments", expected_status=200).get("data", [])
    assert any(c.get("id") == c1_id for c in list_c)

    api_json(
        f"/blog/{user_post_slug}/comments/{c1_id}",
        method="DELETE",
        token=reader_token,
        expected_status=200,
    )

    c2 = api_json(
        f"/blog/{user_post_slug}/comments",
        method="POST",
        data={"body": f"Second comment for staff delete check {SUFFIX}"},
        token=reader_token,
        expected_status=201,
    ).get("data", {})
    c2_id = c2.get("id")
    api_json(
        f"/blog/{user_post_slug}/comments/{c2_id}",
        method="DELETE",
        token=admin_token,
        expected_status=200,
    )
    list_after = api_json(f"/blog/{user_post_slug}/comments", expected_status=200).get("data", [])
    assert not any(c.get("id") in (c1_id, c2_id) for c in list_after)
    print_pass("Comments created, verified in detail & list, and deleted cleanly by commenter and staff")

    # ------------------------------------------------------------------
    # 8. Script-injection blocking (400 Bad Request)
    # ------------------------------------------------------------------
    print("\n--- [8/9] Script-injection blocking ---")
    xss_vectors = [
        "<script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
    ]
    for vec in xss_vectors:
        api_json(
            "/blog",
            method="POST",
            data={"title": f"Probe {vec}", "content": "Clean"},
            token=author_token,
            expected_status=400,
        )
        api_json(
            "/blog",
            method="POST",
            data={"title": "Clean", "summary": f"Probe {vec}", "content": "Clean"},
            token=author_token,
            expected_status=400,
        )
        api_json(
            "/blog",
            method="POST",
            data={"title": "Clean", "summary": "Clean", "content": f"Probe {vec}"},
            token=author_token,
            expected_status=400,
        )
        api_json(
            f"/blog/{user_post_slug}/comments",
            method="POST",
            data={"body": f"Probe {vec}"},
            token=reader_token,
            expected_status=400,
        )
    print_pass("XSS payloads rejected (400) across blog title, summary, content, and comment body")

    # ------------------------------------------------------------------
    # 9. Cleanup & live frontend bundle route check
    # ------------------------------------------------------------------
    print("\n--- [9/9] Cleanup & live frontend bundle check ---")
    for slug in created_blog_slugs:
        api_json(f"/admin/blogs/{slug}", method="DELETE", token=admin_token, expected_status=200)

    all_tags = api_json("/admin/blog-tags", token=admin_token, expected_status=200).get("data", [])
    for tag in all_tags:
        if tag.get("slug") in created_tag_names or tag.get("name") in created_tag_names:
            api_json(
                f"/admin/blog-tags/{tag['id']}",
                method="DELETE",
                token=admin_token,
                expected_status=200,
            )

    # Confirm seeded welcome-to-tyyoj stays intact
    api_json("/blog/welcome-to-tyyoj?lang=en", expected_status=200)
    api_json("/blog/welcome-to-tyyoj?lang=vi", expected_status=200)

    status_html, _, html_bytes = http_raw("GET", "/", base_url=BASE_URL)
    assert status_html == 200, f"GET / returned {status_html}"
    html_text = html_bytes.decode("utf-8", errors="ignore")
    js_paths = re.findall(r'src="(/assets/[^"]+\.js)"', html_text)
    assert js_paths, "No /assets/*.js script tag found in homepage HTML"
    combined_bundle = ""
    for jp in js_paths:
        st, _, js_bytes = http_raw("GET", jp, base_url=BASE_URL)
        assert st == 200, f"GET {jp} returned {st}"
        combined_bundle += js_bytes.decode("utf-8", errors="ignore")

    for route_str in ("/blog", "/posts/new"):
        assert route_str in combined_bundle, f"Frontend entry bundle missing route '{route_str}'"
    print_pass("Cleanup completed and live frontend bundle contains /blog and /posts/new routes")

    print("\n==========================================================")
    print("  ALL BLOG SUBSYSTEM CHECKS PASSED!                       ")
    print("==========================================================")


if __name__ == "__main__":
    main()

"""Comprehensive unit & integration test suite for OmniClipper."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

# Ensure src/ is importable when running `python3 -m unittest discover -s tests`
REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from omni_clipper.agent_installer import _safe_parse_dsh_yaml, register_all_agents
from omni_clipper.config import ClipperConfig, infer_default_target, load_config, save_config
from omni_clipper.extractors.wechat_mp import _parse_wechat_html, normalize_wechat_url
from omni_clipper.extractors.weibo import _format_status_payload, extract_weibo_id
from omni_clipper.extractors.xiaohongshu import (
    _find_xhs_note_dict,
    extract_balanced_json_object,
    parse_srt_blocks,
)
from omni_clipper.extractors.zhihu import _parse_zhihu_html
from omni_clipper.ledger import ClipLedger, canonicalize_source_key
from omni_clipper.mcp_server import TOOLS_SCHEMA
from omni_clipper.models import (
    AssetItem,
    ClipperError,
    ExtractorResult,
    TranscriptPayload,
    TranscriptSegment,
)
from omni_clipper.ocr import ensure_macos_vision_binary, ocr_assets
from omni_clipper.router import detect_source_platform
from omni_clipper.service import run_destinations, run_save
from omni_clipper.staging import create_staging_job, save_job_manifest
from omni_clipper.verifier import verify_and_finalize_media_markdown, verify_article_markdown


class RouterAndLedgerTests(unittest.TestCase):
    def test_detect_all_ten_platforms(self) -> None:
        cases = {
            "https://mp.weixin.qq.com/s/AbCdEf123": "wechat_mp",
            "“mp.weixin.qq.com/s?__biz=MzA1&mid=1&idx=1&sn=abc”": "wechat_mp",
            "http://xhslink.cn/o/abc123XYZ": "xiaohongshu",
            "https://www.xiaohongshu.com/explore/66aabbcc?xsec_token=tok": "xiaohongshu",
            "https://www.rednote.com/explore/66aabbcc": "xiaohongshu",
            "https://v.douyin.com/iYabcde/": "douyin",
            "https://www.iesdouyin.com/share/video/7300000000/": "douyin",
            "https://weixin.qq.com/sph/AbcDef": "wechat_channels",
            "https://channels.weixin.qq.com/finder-preview/pages/feed?token=x": "wechat_channels",
            "https://www.bilibili.com/video/BV1xx411c7mD?p=2": "bilibili",
            "https://b23.tv/abcdef": "bilibili",
            "https://www.bilibili.com/opus/987654321": "bilibili_article",
            "https://youtu.be/dQw4w9WgXcQ": "youtube",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ": "youtube",
            "https://www.zhihu.com/question/12345/answer/67890": "zhihu",
            "https://zhuanlan.zhihu.com/p/11223344": "zhihu",
            "https://weibo.com/1234567890/P1abcDEF": "weibo",
            "https://m.weibo.cn/detail/5099887766": "weibo",
            "https://www.xiaoyuzhoufm.com/episode/65f000111222": "podcast",
            "https://podcasts.apple.com/cn/podcast/foo/id12345?i=1000654321": "podcast",
            "https://example.com/feed.rss": "podcast",
            "https://paulgraham.com/superlinear.html": "web",
            "/tmp/nonexistent_recording.m4a": "local_media",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(detect_source_platform(raw), expected)

    def test_canonicalize_preserves_episode_keys_and_strips_tracking(self) -> None:
        # Bilibili p=1 collapses to root, p=2 stays distinct!
        b1 = canonicalize_source_key("https://bilibili.com/video/BV1xx411c7mD/?p=1&spm_id_from=333.999&vd_source=abc")
        b2 = canonicalize_source_key("https://www.bilibili.com/video/BV1xx411c7mD?p=2&vd_source=abc")
        self.assertEqual(b1, "https://www.bilibili.com/video/BV1xx411c7mD")
        self.assertEqual(b2, "https://www.bilibili.com/video/BV1xx411c7mD?p=2")
        self.assertNotEqual(b1, b2)

        # YouTube short URL canonicalizes to watch?v=
        yt1 = canonicalize_source_key("https://youtu.be/dQw4w9WgXcQ?si=track123")
        yt2 = canonicalize_source_key("https://www.youtube.com/watch?v=dQw4w9WgXcQ&utm_source=share")
        self.assertEqual(yt1, yt2)

        # Xiaohongshu strips transient xsec_token for stable ledger dedup
        x1 = canonicalize_source_key("https://www.xiaohongshu.com/explore/66112233?xsec_token=AAA&xsec_source=pc")
        x2 = canonicalize_source_key("https://www.rednote.com/explore/66112233?xsec_token=BBB")
        self.assertEqual(x1, x2)


class SocialParsersTests(unittest.TestCase):
    def test_wechat_inline_image_preserves_surrounding_paragraph_text(self) -> None:
        url = normalize_wechat_url('“https:\\/\\/mp.weixin.qq.com\\/s\\/test123”')
        self.assertEqual(url, "https://mp.weixin.qq.com/s/test123")

        sample_html = """
        <html>
          <head><meta property="og:title" content="深度架构复盘"/></head>
          <body>
            <a id="js_name">极客工程</a>
            <script>var ct = "1730000000";</script>
            <div id="js_content">
              <p>这是第一段的关键结论文字，绝对不能因为行内图片被误删。<img data-src="https://mmbiz.qpic.cn/mmbiz_png/abc123/640?wx_fmt=png" alt="架构图"/></p>
              <p>这是第二段的补充论证，包含 <strong>核心指标 99.9%</strong>。</p>
            </div>
          </body>
        </html>
        """
        title, author, pub, md, blocked = _parse_wechat_html(sample_html, url)
        self.assertFalse(blocked)
        self.assertEqual(title, "深度架构复盘")
        self.assertEqual(author, "极客工程")
        self.assertTrue(pub.startswith("2024-"))
        self.assertIn("这是第一段的关键结论文字，绝对不能因为行内图片被误删。", md)
        self.assertIn("![架构图](https://mmbiz.qpic.cn/mmbiz_png/abc123/640?wx_fmt=png)", md)
        self.assertIn("**核心指标 99.9%**", md)

    def test_xiaohongshu_initial_state_and_srt_blocks(self) -> None:
        html_doc = """
        <script>
        window.__INITIAL_STATE__ = {
          "note": {
            "noteDetailMap": {
              "66aa": {
                "note": {
                  "type": "normal",
                  "title": "AI 提效工作流",
                  "desc": "正文干货分享",
                  "extra": undefined,
                  "score": NaN,
                  "user": {"nickname": "测试博主"},
                  "imageList": [{"urlDefault": "http://sns-webpic-qc.xhscdn.com/2026/pic1.jpg"}]
                }
              }
            }
          }
        };
        </script>
        """
        state = extract_balanced_json_object(html_doc, "__INITIAL_STATE__")
        self.assertIsNotNone(state)
        assert state is not None
        note = _find_xhs_note_dict(state)
        self.assertIsNotNone(note)
        assert note is not None
        self.assertEqual(note["title"], "AI 提效工作流")

        srt = "1\n00:00:01,000 --> 00:00:03,500\n大家好欢迎来到测试频道\n\n2\n00:00:03,600 --> 00:00:06,200\n今天拆解第 2 个关键技巧\n"
        segs = parse_srt_blocks(srt)
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[0].text, "大家好欢迎来到测试频道")
        self.assertEqual(segs[1].text, "今天拆解第 2 个关键技巧")

    def test_zhihu_and_weibo_parsers(self) -> None:
        zhihu_payload = {
            "initialState": {
                "entities": {
                    "answers": {
                        "9988": {
                            "question": {"title": "如何设计高质量本地 Agent 工具？"},
                            "author": {"name": "系统架构师"},
                            "createdTime": 1731000000,
                            "content": "<p>核心原则是确定性逻辑与大模型语义推理解耦。</p><img data-original='https://pic1.zhimg.com/v2-demo_r.jpg'/>",
                        }
                    }
                }
            }
        }
        zhihu_html = f'<html><body><script id="js-initialData">{json.dumps(zhihu_payload)}</script></body></html>'
        parsed = _parse_zhihu_html(zhihu_html, "https://www.zhihu.com/question/1122/answer/9988")
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed[0], "如何设计高质量本地 Agent 工具？")
        self.assertEqual(parsed[1], "系统架构师")
        self.assertIn("https://pic1.zhimg.com/v2-demo_r.jpg", parsed[3])

        self.assertEqual(extract_weibo_id("https://weibo.com/1642088277/P9xYz123"), "P9xYz123")
        wb_status = {
            "user": {"screen_name": "开源观察"},
            "created_at": "Sat Nov 30 12:00:00 +0800 2026",
            "longText": {"longTextContent": "这是一篇完整展开后的微博长文，讨论本地 MCP 架构。"},
            "pics": [{"large": {"url": "https://wx1.sinaimg.cn/large/pic01.jpg"}}],
            "retweeted_status": {
                "user": {"screen_name": "原作者"},
                "text": "这是被转发的原始微博第一现场<br/>含换行。",
            },
        }
        w_title, w_author, w_pub, w_md, w_imgs = _format_status_payload(wb_status)
        self.assertEqual(w_author, "开源观察")
        self.assertEqual(w_pub, "2026-11-30")
        self.assertIn("完整展开后的微博长文", w_md)
        self.assertIn("> **转发 @原作者：**", w_md)
        self.assertEqual(len(w_imgs), 1)


@unittest.skipUnless(sys.platform == "darwin", "macOS Apple Vision test only runs on Darwin")
class MacOSVisionOCRTests(unittest.TestCase):
    def test_compile_and_recognize_chinese_and_english_card(self) -> None:
        with tempfile.TemporaryDirectory(prefix="omni_ocr_test_") as tmp:
            tmp_dir = Path(tmp)
            vision_bin = ensure_macos_vision_binary(tmp_dir)
            self.assertIsNotNone(vision_bin)
            assert vision_bin is not None
            self.assertTrue(os.access(vision_bin, os.X_OK))

            # Render a synthetic PNG card with Chinese + English + numbers using pure CoreGraphics + CoreText
            gen_src = tmp_dir / "render_card.m"
            img_path = tmp_dir / "card.png"
            gen_src.write_text(
                r"""
                #import <Foundation/Foundation.h>
                #import <CoreGraphics/CoreGraphics.h>
                #import <CoreText/CoreText.h>
                #import <ImageIO/ImageIO.h>
                int main(int argc, const char * argv[]) {
                    @autoreleasepool {
                        int w = 900, h = 240;
                        CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
                        CGContextRef ctx = CGBitmapContextCreate(
                            NULL, w, h, 8, w * 4, cs,
                            (CGBitmapInfo)kCGImageAlphaPremultipliedLast
                        );
                        CGContextSetRGBFillColor(ctx, 1, 1, 1, 1);
                        CGContextFillRect(ctx, CGRectMake(0, 0, w, h));
                        CTFontRef font = CTFontCreateWithName(CFSTR("PingFangSC-Semibold"), 44.0, NULL);
                        CGColorRef black = CGColorCreateGenericRGB(0, 0, 0, 1);
                        NSDictionary *attrs = @{
                            (__bridge id)kCTFontAttributeName: (__bridge id)font,
                            (__bridge id)kCTForegroundColorAttributeName: (__bridge id)black
                        };
                        NSAttributedString *as = [[NSAttributedString alloc]
                            initWithString:@"小红书卡片 OmniClipper 98.6%"
                            attributes:attrs];
                        CTLineRef line = CTLineCreateWithAttributedString((__bridge CFAttributedStringRef)as);
                        CGContextSetTextPosition(ctx, 40, 100);
                        CTLineDraw(line, ctx);
                        CGImageRef img = CGBitmapContextCreateImage(ctx);
                        NSURL *url = [NSURL fileURLWithPath:[NSString stringWithUTF8String:argv[1]]];
                        CGImageDestinationRef dest = CGImageDestinationCreateWithURL(
                            (__bridge CFURLRef)url, CFSTR("public.png"), 1, NULL
                        );
                        CGImageDestinationAddImage(dest, img, NULL);
                        CGImageDestinationFinalize(dest);
                        CFRelease(dest);
                        CGImageRelease(img);
                        CFRelease(line);
                        CGColorRelease(black);
                        CFRelease(font);
                        CGContextRelease(ctx);
                        CGColorSpaceRelease(cs);
                    }
                    return 0;
                }
                """,
                encoding="utf-8",
            )
            gen_bin = tmp_dir / "render_card"
            subprocess.run(
                [
                    "/usr/bin/clang",
                    "-fobjc-arc",
                    str(gen_src),
                    "-framework",
                    "Foundation",
                    "-framework",
                    "CoreGraphics",
                    "-framework",
                    "CoreText",
                    "-framework",
                    "ImageIO",
                    "-o",
                    str(gen_bin),
                ],
                check=True,
                capture_output=True,
            )
            subprocess.run([str(gen_bin), str(img_path)], check=True, capture_output=True)
            self.assertTrue(img_path.is_file())

            # Probe direct Vision call to detect whether IOSurface is allowed in the current process sandbox
            raw_probe = subprocess.run([vision_bin, str(img_path)], capture_output=True, text=True, check=True)
            probe_rows = json.loads(raw_probe.stdout)
            iosurface_blocked = (
                isinstance(probe_rows, list)
                and probe_rows
                and not probe_rows[0].get("ok")
                and "CVPixelBuffer" in str(probe_rows[0].get("error") or "")
            )

            item = AssetItem(
                asset_id="img_01.png",
                placeholder="asset://img_01.png",
                local_path=str(img_path),
                original_url="https://sns.xhscdn.com/card.png",
                kind="carousel",
            )
            status = ocr_assets([item], home=tmp_dir)
            if iosurface_blocked:
                # Inside strict IOKit-denied sandbox, dispatcher must gracefully delegate rather than silently drop OCR!
                self.assertEqual(status, "delegate_to_host_vision")
                self.assertEqual(item.ocr_text, "")
            else:
                self.assertEqual(status, "completed_local")
                self.assertEqual(item.ocr_engine, "macos_vision")
                self.assertIn("OmniClipper", item.ocr_text)
                self.assertIn("小红书", item.ocr_text)


class VerifierAndSinksTests(unittest.TestCase):
    def _sample_video_result(self, job_dir: Path, lang: str = "ai-zh") -> ExtractorResult:
        segs = [
            TranscriptSegment(0.0, 3.2, "大家好欢迎来到本期架构实战"),
            TranscriptSegment(3.3, 7.5, "核心延迟降低了 -12.5% 非常显著"),
            TranscriptSegment(9.8, 14.0, "下面看第三个摩型参数细节"),
        ]
        return ExtractorResult(
            job_id="job_test_video",
            platform="bilibili",
            content_kind="video",
            source_url="https://www.bilibili.com/video/BV1test",
            canonical_url="https://www.bilibili.com/video/BV1test",
            title="架构实战分享",
            author="UP主小张",
            published_at="2026-11-30",
            transcript=TranscriptPayload(
                segments=segs,
                full_text="\n".join(s.text for s in segs),
                language=lang,
                duration_sec=14.0,
                source_kind="subtitles",
            ),
            staging_dir=str(job_dir),
        )

    def test_video_verifier_append_source_transcript_and_summary_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = self._sample_video_result(Path(tmp))
            summary_md = (
                "## 架构实战分享\n\n"
                "**摘要**\n本期介绍了核心延迟降低 -12.5% 的架构实践。\n\n"
                "**亮点汇总**\n- [00:03] 延迟下降 -12.5%\n\n"
                "**关键词**\n#架构 #性能优化\n\n"
                "**分段视频总结**\n（00:00 - 核心结论）\n讲解了延迟优化与模型参数细节。\n"
            )
            # 1) append_source_transcript=True with homophone revision on segment 3 ("摩型" -> "模型")
            final_md, report = verify_and_finalize_media_markdown(
                res,
                summary_md,
                title="架构实战分享",
                content_mode="summary_and_transcript",
                append_source_transcript=True,
                revisions=[{"start": 3, "end": 3, "text": "下面看第三个模型参数细节"}],
            )
            self.assertTrue(report["verified"])
            self.assertEqual(report["revised_blocks"], 1)
            self.assertIn("**全文逐字稿（必须完整输出）**", final_md)
            self.assertIn("下面看第三个模型参数细节", final_md)

            # 2) Manual transcript with a missing segment MUST be blocked with exact segment index
            broken_md = summary_md + "\n**全文逐字稿（必须完整输出）**\n大家好欢迎来到本期架构实战。下面看第三个摩型参数细节。\n"
            with self.assertRaises(ClipperError) as ctx:
                verify_and_finalize_media_markdown(
                    res,
                    broken_md,
                    title="架构实战分享",
                    content_mode="summary_and_transcript",
                    append_source_transcript=False,
                )
            self.assertEqual(ctx.exception.code, "transcript_verification_failed")
            self.assertEqual(ctx.exception.details["segment_start"], 2)

            # 3) summary_only strips transcript and validates structure
            only_md, only_rep = verify_and_finalize_media_markdown(
                res,
                final_md,
                title="架构实战分享",
                content_mode="summary_only",
            )
            self.assertEqual(only_rep["mode"], "summary_only")
            self.assertNotIn("全文逐字稿", only_md)

    def test_article_verifier_and_dual_sinks_obsidian_plus_feishu(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "clipper_home"
            vault = base / "ObsidianVault"
            (vault / "公众号精选").mkdir(parents=True, exist_ok=True)

            cfg = ClipperConfig(
                obsidian_root=str(vault),
                default_target="obsidian",
            )
            save_config(cfg, home)

            job_id, job_dir = create_staging_job(home)
            img1 = job_dir / "assets" / "img_01.jpg"
            img2 = job_dir / "assets" / "img_02.png"
            img1.write_bytes(b"\xff\xd8\xff\xe0" + b"fakejpegdata" * 20)
            img2.write_bytes(b"\x89PNG\r\n\x1a\n" + b"fakepngdata" * 20)

            ext_res = ExtractorResult(
                job_id=job_id,
                platform="wechat_mp",
                content_kind="article",
                source_url="https://mp.weixin.qq.com/s/demoArticle",
                canonical_url="https://mp.weixin.qq.com/s/demoArticle",
                title="本地剪藏引擎设计",
                author="架构专栏",
                published_at="2026-11-30",
                raw_markdown="导语\n\n![图1](asset://img_01.jpg)\n\n正文\n\n![图2](asset://img_02.png)",
                assets=[
                    AssetItem("img_01.jpg", "asset://img_01.jpg", str(img1), "https://mmbiz.qpic.cn/1", "image", "图1", bytes_size=250),
                    AssetItem("img_02.png", "asset://img_02.png", str(img2), "https://mmbiz.qpic.cn/2", "image", "图2", bytes_size=250),
                ],
                tags=["AI", "知识管理"],
                staging_dir=str(job_dir),
            )
            save_job_manifest(ext_res)

            # Missing img_02 must trigger missing_article_assets gate
            incomplete_body = "一句话总结。\n\n---\n\n导语\n\n![图1](asset://img_01.jpg)\n\n正文。"
            with self.assertRaises(ClipperError) as ctx:
                verify_article_markdown(ext_res, incomplete_body, title="本地剪藏引擎设计")
            self.assertEqual(ctx.exception.code, "missing_article_assets")

            valid_body = (
                "本文拆解了本地剪藏引擎的三层解耦设计，兼顾零 API 成本与防盗链图片归档。\n\n"
                "1. **确定性抓取** — 本地统一落盘防盗链原图。\n"
                "2. **双端知识库写入** — 同时打通 Obsidian 与飞书 Wiki。\n\n"
                "---\n\n"
                "导语内容，包含自定义标签说明 <CustomNode> 与代码块：\n\n"
                "```html\n<div class='keep'>raw</div>\n```\n\n"
                "![图1](asset://img_01.jpg)\n\n"
                "第二部分核心正文。\n\n"
                "![图2](asset://img_02.png)\n"
            )

            captured_feishu_calls: List[Dict[str, Any]] = []

            def fake_lark_run(cmd: List[str], cwd: str = None, **kwargs: Any) -> subprocess.CompletedProcess[str]:
                stage_p = Path(cwd) if cwd else None
                draft_txt = (stage_p / "_draft.md").read_text(encoding="utf-8") if stage_p and (stage_p / "_draft.md").exists() else ""
                assets_exist = [p.name for p in (stage_p / "_assets").iterdir()] if stage_p and (stage_p / "_assets").exists() else []
                captured_feishu_calls.append({"cmd": cmd, "cwd": cwd, "draft": draft_txt, "assets": sorted(assets_exist)})
                if "wiki" in cmd and "+node-create" in cmd:
                    out = {"ok": True, "identity": "user", "data": {"node": {"node_token": "wikcnNode123", "obj_token": "doxcnObj456", "url": "https://feishu.cn/wiki/wikcnNode123"}}}
                else:
                    out = {"ok": True, "identity": "user", "data": {"doc_id": "doxcnObj456", "doc_url": "https://feishu.cn/wiki/wikcnNode123"}}
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(out), stderr="")

            with mock.patch("omni_clipper.sinks.feishu_sink.find_lark_cli", return_value="/opt/homebrew/bin/lark-cli"), mock.patch(
                "omni_clipper.sinks.feishu_sink.subprocess.run", side_effect=fake_lark_run
            ):
                outcome = run_save(
                    job_id=job_id,
                    title="本地剪藏引擎设计",
                    markdown_body=valid_body,
                    target="both",
                    content_mode="article",
                    obsidian_subfolder="公众号精选",
                    tags=["开源"],
                    feishu_space_id="7300012345",
                    home=home,
                )

            self.assertTrue(outcome["ok"])
            self.assertEqual(outcome["obsidian_assets_saved"], 2)
            obs_file = Path(outcome["obsidian_path"])
            self.assertTrue(obs_file.is_file())
            obs_content = obs_file.read_text(encoding="utf-8")
            self.assertIn("platform: wechat_mp", obs_content)
            self.assertIn("_assets/本地剪藏引擎设计_", obs_content)
            self.assertNotIn("asset://", obs_content)

            # Verify Feishu space_id root took the 2-step `wiki +node-create` -> `docs +update overwrite` path
            self.assertEqual(len(captured_feishu_calls), 2)
            self.assertIn("+node-create", captured_feishu_calls[0]["cmd"])
            self.assertIn("+update", captured_feishu_calls[1]["cmd"])
            draft_sent = captured_feishu_calls[1]["draft"]
            self.assertIn("@./_assets/img_01.jpg", draft_sent)
            self.assertIn("@./_assets/img_02.png", draft_sent)
            self.assertIn("&lt;CustomNode&gt;", draft_sent)
            self.assertIn("<div class='keep'>raw</div>", draft_sent)
            self.assertEqual(captured_feishu_calls[1]["assets"], ["img_01.jpg", "img_02.png"])
            self.assertEqual(outcome["feishu_url"], "https://feishu.cn/wiki/wikcnNode123")

            # Verify destinations + dedup ledger lookup
            dests = run_destinations(target="obsidian", check_url="https://mp.weixin.qq.com/s/demoArticle", home=home)
            self.assertIn("公众号精选", dests["obsidian"]["folders"])
            self.assertEqual(len(dests["existing_clips"]), 1)


class MultiAgentInstallerTests(unittest.TestCase):
    def test_safe_registration_idempotency_and_uninstall_across_all_agents(self) -> None:
        with tempfile.TemporaryDirectory(prefix="omni_agents_home_") as tmp:
            fake_home = Path(tmp)
            # Pre-populate realistic configs with sibling servers, comments, and !!js YAML tags
            (fake_home / ".gemini" / "config").mkdir(parents=True)
            (fake_home / ".gemini" / "config" / "mcp_config.json").write_text(
                json.dumps({"mcpServers": {"existing-mcp": {"command": "node", "args": ["srv.js"]}}}, indent=2),
                encoding="utf-8",
            )

            (fake_home / ".dsh").mkdir(parents=True)
            dsh_yaml_initial = (
                "# User custom DeepSeek Harness settings\n"
                "model: deepseek-reasoner\n"
                "hook: !!js |\n"
                "  () => true\n"
                "mcp-manager:\n"
                "  # Keep existing server comment\n"
                "  servers:\n"
                "    github:\n"
                '      transport: "stdio"\n'
                '      command: "npx"\n'
                '      args: ["-y", "gh-mcp"]\n'
                "      enabled: true\n"
                "# Footer comment\n"
            )
            (fake_home / ".dsh" / "settings.yaml").write_text(dsh_yaml_initial, encoding="utf-8")

            (fake_home / ".workbuddy").mkdir(parents=True)
            (fake_home / ".workbuddy" / "mcp.json").write_text(
                json.dumps({"mcpServers": {"wb-helper": {"type": "stdio", "command": "wb", "args": []}}}, indent=2),
                encoding="utf-8",
            )

            (fake_home / ".claude.json").write_text(
                json.dumps({"numStartups": 42, "mcpServers": {"other": {"type": "stdio", "command": "echo"}}}, indent=2),
                encoding="utf-8",
            )
            (fake_home / ".cursor").mkdir(parents=True)
            (fake_home / ".codex").mkdir(parents=True)
            (fake_home / ".codex" / "config.toml").write_text(
                'model = "gpt-5"\n\n[mcp_servers.other]\ncommand = "other"\nargs = []\n',
                encoding="utf-8",
            )

            # 1) First install
            res1 = register_all_agents(home_dir=fake_home, explicit_bin="/usr/local/bin/omni-clipper", include_undetected=True)
            by_agent1 = {r.agent: r for r in res1}
            for expected_agent in ("antigravity", "deepseek-harness", "workbuddy", "claude-code", "claude-desktop", "cursor", "codex"):
                self.assertIn(by_agent1[expected_agent].action, ("installed", "updated"), msg=expected_agent)

            # Verify DeepSeek Harness YAML comments, !!js tag, sibling `github`, and `transport: "stdio"`
            dsh_after = (fake_home / ".dsh" / "settings.yaml").read_text(encoding="utf-8")
            self.assertIn("# User custom DeepSeek Harness settings", dsh_after)
            self.assertIn("# Keep existing server comment", dsh_after)
            self.assertIn("# Footer comment", dsh_after)
            self.assertIn("hook: !!js", dsh_after)
            parsed_dsh = _safe_parse_dsh_yaml(dsh_after)
            self.assertIn("github", parsed_dsh["mcp-manager"]["servers"])
            self.assertEqual(parsed_dsh["mcp-manager"]["servers"]["omni-clipper"]["transport"], "stdio")
            self.assertEqual(parsed_dsh["mcp-manager"]["servers"]["omni-clipper"]["command"], "/usr/local/bin/omni-clipper")
            self.assertTrue((fake_home / ".dsh" / "skills" / "omni-clipper" / "SKILL.md").is_file())

            # Verify WorkBuddy `type: "stdio"` + skill
            wb_doc = json.loads((fake_home / ".workbuddy" / "mcp.json").read_text(encoding="utf-8"))
            self.assertIn("wb-helper", wb_doc["mcpServers"])
            self.assertEqual(wb_doc["mcpServers"]["omni-clipper"]["type"], "stdio")
            self.assertTrue((fake_home / ".workbuddy" / "skills" / "omni-clipper" / "SKILL.md").is_file())

            # Verify backup files were created
            self.assertTrue((fake_home / ".dsh" / "settings.yaml.omni-clipper.bak").is_file())
            self.assertTrue((fake_home / ".claude.json.omni-clipper.bak").is_file())

            # 2) Second run must be 100% idempotent ("unchanged")
            res2 = register_all_agents(home_dir=fake_home, explicit_bin="/usr/local/bin/omni-clipper", include_undetected=True)
            for r in res2:
                self.assertEqual(r.action, "unchanged", msg=f"{r.agent} was not idempotent")

            # 3) Uninstall removes omni-clipper cleanly while keeping all user sibling configs intact
            res3 = register_all_agents(home_dir=fake_home, explicit_bin="/usr/local/bin/omni-clipper", uninstall=True, include_undetected=True)
            by_agent3 = {r.agent: r for r in res3}
            self.assertEqual(by_agent3["deepseek-harness"].action, "removed")
            self.assertEqual(by_agent3["workbuddy"].action, "removed")
            parsed_dsh_uninst = _safe_parse_dsh_yaml((fake_home / ".dsh" / "settings.yaml").read_text(encoding="utf-8"))
            self.assertIn("github", parsed_dsh_uninst["mcp-manager"]["servers"])
            self.assertNotIn("omni-clipper", parsed_dsh_uninst["mcp-manager"]["servers"])
            self.assertFalse((fake_home / ".dsh" / "skills" / "omni-clipper").exists())

            claude_after = json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))
            self.assertEqual(claude_after["numStartups"], 42)
            self.assertIn("other", claude_after["mcpServers"])
            self.assertNotIn("omni-clipper", claude_after["mcpServers"])


class McpServerProtocolAndSchemaTests(unittest.TestCase):
    def test_tool_schemas_satisfy_deepseek_harness_and_strict_clients(self) -> None:
        allowed_types = {"string", "boolean", "integer", "number", "array", "object"}
        for tool in TOOLS_SCHEMA:
            prefixed_name = f"mcp__omni-clipper__{tool['name']}"
            self.assertLessEqual(len(prefixed_name), 64)
            schema = tool["inputSchema"]
            self.assertEqual(schema.get("type"), "object")
            for prop_name, prop_spec in schema.get("properties", {}).items():
                self.assertIn(prop_spec.get("type"), allowed_types, msg=f"{tool['name']}.{prop_name}")

    def test_live_stdio_mcp_subprocess_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="omni_mcp_live_") as tmp:
            env = dict(os.environ)
            env["PYTHONPATH"] = str(SRC_ROOT)
            env["OMNI_CLIPPER_HOME"] = tmp

            proc = subprocess.Popen(
                [sys.executable, "-m", "omni_clipper.cli", "mcp"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
            )
            try:
                assert proc.stdin is not None and proc.stdout is not None
                requests = [
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "clipper_config", "arguments": {"action": "set", "obsidian_root": str(Path(tmp) / "Vault")}}},
                ]
                for req in requests:
                    proc.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
                proc.stdin.flush()
                proc.stdin.close()

                lines = [json.loads(ln.decode("utf-8")) for ln in proc.stdout.read().splitlines() if ln.strip()]
                self.assertEqual(len(lines), 3)  # notification produces no response
                self.assertEqual(lines[0]["id"], 1)
                self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "omni-clipper")
                self.assertEqual(lines[1]["id"], 2)
                self.assertEqual(len(lines[1]["result"]["tools"]), 5)
                self.assertEqual(lines[2]["id"], 3)
                self.assertFalse(lines[2]["result"]["isError"])
                cfg_payload = json.loads(lines[2]["result"]["content"][0]["text"])
                self.assertTrue(cfg_payload["ok"])
                self.assertTrue(cfg_payload["config"]["obsidian_root"].endswith("Vault"))
            finally:
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()
                proc.wait(timeout=10)

    def test_infer_default_target(self) -> None:
        self.assertEqual(infer_default_target("/some/vault", False), "obsidian")
        self.assertEqual(infer_default_target("", True), "feishu")
        self.assertEqual(infer_default_target("", False, notion_ready=True), "notion")
        self.assertEqual(infer_default_target("", False, wecom_ready=True), "wecom_doc")
        self.assertEqual(infer_default_target("", False, dingtalk_ready=True), "dingtalk_doc")
        self.assertEqual(infer_default_target("", False), "obsidian")


class WindowsAndMultiSinkTests(unittest.TestCase):
    def test_parse_target_sinks_aliases_and_combinations(self) -> None:
        from omni_clipper.config import parse_target_sinks
        from omni_clipper.sinks import extract_notion_id

        self.assertEqual(parse_target_sinks("both"), ["obsidian", "feishu"])
        self.assertEqual(parse_target_sinks("企业微信文档"), ["wecom_doc"])
        self.assertEqual(parse_target_sinks("钉钉知识库"), ["dingtalk_doc"])
        self.assertEqual(
            parse_target_sinks("obsidian, notion, 企业微信, 钉钉文档, 飞书"),
            ["obsidian", "notion", "wecom_doc", "dingtalk_doc", "feishu"],
        )
        self.assertEqual(
            extract_notion_id("https://www.notion.so/myteam/AI-Inbox-1234567890abcdef1234567890abcdef?v=999"),
            "12345678-90ab-cdef-1234-567890abcdef",
        )

    def test_windows_agent_paths_and_winrt_ocr_dispatch(self) -> None:
        with tempfile.TemporaryDirectory(prefix="omni_win32_") as tmp:
            fake_home = Path(tmp)
            img_file = fake_home / "slide.png"
            img_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"winimg" * 20)

            with mock.patch("omni_clipper.agent_installer.sys.platform", "win32"):
                results = register_all_agents(
                    home_dir=fake_home,
                    explicit_bin=r"C:\Users\Demo\.local\bin\omni-clipper.exe",
                    include_undetected=True,
                )
                by_agent = {r.agent: r for r in results}
                self.assertEqual(by_agent["claude-desktop"].action, "installed")
                self.assertIn("AppData", by_agent["claude-desktop"].mcp_config_path or "")
                self.assertEqual(by_agent["deepseek-harness"].action, "installed")
                self.assertEqual(by_agent["workbuddy"].action, "installed")

            fake_ps_output = json.dumps([{"path": str(img_file), "ok": True, "text": "Windows 原生离线识别 100%"}])
            with mock.patch("omni_clipper.ocr.dispatcher.sys.platform", "win32"), mock.patch(
                "omni_clipper.ocr.dispatcher._find_windows_powershell",
                return_value=r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            ), mock.patch(
                "omni_clipper.ocr.dispatcher.subprocess.run",
                return_value=subprocess.CompletedProcess(["powershell.exe"], 0, stdout=fake_ps_output, stderr=""),
            ):
                asset = AssetItem("img_01.png", "asset://img_01.png", str(img_file), "https://xhs.com/1.png", "carousel")
                st = ocr_assets([asset], home=fake_home)
                self.assertEqual(st, "completed_local")
                self.assertEqual(asset.ocr_engine, "windows_media_ocr")
                self.assertIn("Windows 原生离线识别", asset.ocr_text)

    def test_five_sinks_simultaneous_archive_notion_wecom_dingtalk_obsidian(self) -> None:
        import httpx

        with tempfile.TemporaryDirectory(prefix="omni_5sinks_") as tmp:
            base = Path(tmp)
            home = base / "home"
            vault = base / "Vault"
            vault.mkdir(parents=True)

            cfg = ClipperConfig(
                obsidian_root=str(vault),
                default_target="obsidian,notion,wecom_doc,dingtalk_doc",
                notion_api_key="ntn_test_secret_key_123456",
                notion_default_parent_id="https://www.notion.so/Inbox-1234567890abcdef1234567890abcdef",
                wecom_corp_id="ww_corp_test",
                wecom_corp_secret="wecom_secret_987654",
                wecom_admin_users="zhangsan",
                dingtalk_app_key="ding_app_key",
                dingtalk_app_secret="ding_secret_456789",
                dingtalk_operator_id="union_op_001",
                dingtalk_default_workspace_id="ws_ding_01",
            )
            save_config(cfg, home)

            # Confirm secret masking works
            masked = cfg.to_masked_dict()
            self.assertIn("****", masked["notion_api_key"])
            self.assertIn("****", masked["wecom_corp_secret"])
            self.assertIn("****", masked["dingtalk_app_secret"])

            job_id, job_dir = create_staging_job(home)
            img1 = job_dir / "assets" / "img_01.jpg"
            img1.write_bytes(b"\xff\xd8\xff\xe0" + b"jpegbytes" * 20)
            ext_res = ExtractorResult(
                job_id=job_id,
                platform="zhihu",
                content_kind="article",
                source_url="https://zhuanlan.zhihu.com/p/889900",
                canonical_url="https://zhuanlan.zhihu.com/p/889900",
                title="多平台文档归档架构",
                author="开源作者",
                published_at="2026-11-30",
                raw_markdown="核心正文\n\n![架构图](asset://img_01.jpg)",
                assets=[
                    AssetItem("img_01.jpg", "asset://img_01.jpg", str(img1), "https://pic1.zhimg.com/v2-demo.jpg", "image", "架构图", bytes_size=200)
                ],
                tags=["架构", "MCP"],
                staging_dir=str(job_dir),
            )
            save_job_manifest(ext_res)

            api_calls: List[str] = []

            def mock_handler(request: httpx.Request) -> httpx.Response:
                u = str(request.url)
                api_calls.append(f"{request.method} {request.url.host}{request.url.path}")
                # Notion mocks
                if "api.notion.com/v1/file_uploads" in u and u.endswith("/send"):
                    return httpx.Response(200, json={"id": "fup_001", "status": "uploaded"})
                if u.endswith("api.notion.com/v1/file_uploads"):
                    return httpx.Response(200, json={"id": "fup_001"})
                if "api.notion.com/v1/databases/" in u:
                    return httpx.Response(
                        200,
                        json={
                            "id": "12345678-90ab-cdef-1234-567890abcdef",
                            "properties": {
                                "标题": {"type": "title"},
                                "来源": {"type": "url"},
                                "标签": {"type": "multi_select"},
                            },
                        },
                    )
                if u.endswith("api.notion.com/v1/pages"):
                    return httpx.Response(200, json={"id": "page_notion_888", "url": "https://www.notion.so/page_notion_888"})
                if u.endswith("api.notion.com/v1/search"):
                    return httpx.Response(200, json={"results": [{"id": "db_1", "object": "database", "title": [{"plain_text": "知识库"}], "url": "https://notion.so/db_1"}]})

                # WeCom mocks
                if "qyapi.weixin.qq.com/cgi-bin/gettoken" in u:
                    return httpx.Response(200, json={"errcode": 0, "access_token": "wecom_tok_123"})
                if "wedoc/create_doc" in u:
                    return httpx.Response(200, json={"errcode": 0, "docid": "wedoc_999", "url": "https://doc.weixin.qq.com/doc/w3_999?scode=keepme"})
                if "wedoc/image_upload" in u:
                    return httpx.Response(200, json={"errcode": 0, "url": "https://wework.qpic.cn/wwpic/hosted_01.jpg"})
                if "wedoc/document/get" in u:
                    return httpx.Response(200, json={"errcode": 0, "version": 1})
                if "wedoc/document/batch_update" in u:
                    return httpx.Response(200, json={"errcode": 0})

                # DingTalk mocks
                if "api.dingtalk.com/v1.0/oauth2/accessToken" in u:
                    return httpx.Response(200, json={"accessToken": "dt_tok_123"})
                if "api.dingtalk.com/v1.0/doc/workspaces/ws_ding_01/docs" in u:
                    return httpx.Response(200, json={"docKey": "alidoc_777", "url": "https://alidocs.dingtalk.com/i/nodes/alidoc_777"})
                if "api.dingtalk.com/v1.0/doc/suites/documents/alidoc_777/content" in u:
                    return httpx.Response(200, json={"success": True})
                if "api.dingtalk.com/v1.0/doc/workspaces" in u:
                    return httpx.Response(200, json={"workspaces": [{"workspaceId": "ws_ding_01", "name": "团队知识库"}]})

                return httpx.Response(404, json={"error": f"unhandled {u}"})

            orig_client = httpx.Client
            transport = httpx.MockTransport(mock_handler)

            def patched_client(*args: Any, **kwargs: Any) -> httpx.Client:
                kwargs["transport"] = transport
                return orig_client(*args, **kwargs)

            body_md = (
                "一句话总结多端知识库同步机制。\n\n"
                "1. **统一模型** — 一次提取，多端分发。\n\n"
                "---\n\n"
                "核心正文详解。\n\n"
                "![架构图](asset://img_01.jpg)\n"
            )

            with mock.patch("httpx.Client", side_effect=patched_client):
                saved = run_save(
                    job_id=job_id,
                    title="多平台文档归档架构",
                    markdown_body=body_md,
                    home=home,
                )
                dests = run_destinations(target="notion,wecom_doc,dingtalk_doc", home=home)

            self.assertTrue(saved["ok"])
            self.assertEqual(saved["targets"], ["obsidian", "notion", "wecom_doc", "dingtalk_doc"])
            self.assertTrue(Path(saved["obsidian_path"]).is_file())
            self.assertEqual(saved["notion_url"], "https://www.notion.so/page_notion_888")
            self.assertEqual(saved["wecom_url"], "https://doc.weixin.qq.com/doc/w3_999?scode=keepme")
            self.assertEqual(saved["dingtalk_url"], "https://alidocs.dingtalk.com/i/nodes/alidoc_777")
            self.assertEqual(len(dests["notion"]["items"]), 1)
            self.assertEqual(len(dests["dingtalk_doc"]["workspaces"]), 1)

            # Verify ClipLedger persisted remote_urls across all cloud sinks
            ledger = ClipLedger(home / "ledger.sqlite3")
            history = ledger.find_existing("https://zhuanlan.zhihu.com/p/889900")
            self.assertEqual(len(history), 1)
            self.assertIn("notion", history[0]["remote_urls"])
            self.assertIn("wecom_doc", history[0]["remote_urls"])
            self.assertIn("dingtalk_doc", history[0]["remote_urls"])


if __name__ == "__main__":
    unittest.main()

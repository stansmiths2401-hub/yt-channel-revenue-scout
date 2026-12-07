"""yt-channel-revenue-scout: Quét toàn bộ video kênh YouTube, tính Outlier & ước tính AdSense."""

from __future__ import annotations

import os
import re

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from dotenv import load_dotenv
from plotly.subplots import make_subplots

from youtube_api import (
    YouTubeAPIError,
    parse_channel_inputs,
    scan_channel_all_time,
)

load_dotenv()

st.set_page_config(
    page_title="YouTube Channel Revenue Scout",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

FILTER_OPTIONS = [
    "Chỉ YouTube Shorts (<= 180s)",
    "Chỉ Video Dài (> 180s)",
    "Tất cả video",
]


def resolve_api_key(sidebar_key: str) -> tuple[str, str]:
    """Resolve YOUTUBE_API_KEY from UI, environment/.env, or st.secrets without hardcoding."""
    if sidebar_key and sidebar_key.strip():
        return sidebar_key.strip(), "UI Sidebar"

    env_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    if env_key:
        return env_key, "Biến môi trường / .env"

    try:
        secret_key = str(st.secrets.get("YOUTUBE_API_KEY", "")).strip()
        if secret_key:
            return secret_key, "st.secrets"
    except Exception:
        pass

    return "", "Chưa cấu hình"


@st.cache_data(ttl=3600, show_spinner=False)
def cached_scan_channel(
    _api_key: str,
    channel_input: str,
    filter_type: str,
) -> dict:
    """Cache YouTube API results by (channel_input, filter_type) for 1 hour to save quota."""
    return scan_channel_all_time(
        api_key=_api_key,
        channel_input=channel_input,
        filter_type=filter_type,
    )


def format_vnd(amount: float) -> str:
    """Format VND amount with thousand separators."""
    return f"{amount:,.0f}"


def format_usd(amount: float) -> str:
    """Format USD amount cleanly."""
    return f"${amount:,.2f}"


def format_compact_vnd(amount: float) -> str:
    """Format large VND values compactly for KPI cards."""
    if amount >= 1_000_000_000:
        return f"{amount / 1_000_000_000:,.2f} tỷ"
    if amount >= 1_000_000:
        return f"{amount / 1_000_000:,.2f} tr"
    return f"{amount:,.0f} đ"


def compute_video_metrics(
    videos: list[dict],
    rpm_min: float,
    rpm_max: float,
    exchange_rate: float,
    apply_tax: bool,
    tax_pct: float,
) -> pd.DataFrame:
    """Build video DataFrame with realtime revenue calculations."""
    if not videos:
        return pd.DataFrame()

    df = pd.DataFrame(videos).copy()
    df["published_dt"] = pd.to_datetime(df["published_at"], utc=True, errors="coerce")
    df["month"] = df["published_dt"].dt.strftime("%Y-%m").fillna("Unknown")
    df["published_date"] = df["published_dt"].dt.strftime("%Y-%m-%d").fillna("")

    net_factor = (1.0 - tax_pct / 100.0) if apply_tax else 1.0
    df["rev_usd_min"] = (df["view_count"] / 1000.0) * rpm_min
    df["rev_usd_max"] = (df["view_count"] / 1000.0) * rpm_max
    df["rev_vnd_min"] = df["rev_usd_min"] * exchange_rate * net_factor
    df["rev_vnd_max"] = df["rev_usd_max"] * exchange_rate * net_factor
    df["rev_vnd_range"] = df.apply(
        lambda r: f"{format_vnd(r['rev_vnd_min'])} - {format_vnd(r['rev_vnd_max'])} đ",
        axis=1,
    )
    return df


def apply_outlier_scores(df: pd.DataFrame, outlier_baseline: str) -> pd.DataFrame:
    """Calculate per-channel Outlier Score (x) using mean or median baseline."""
    result = df.copy()
    if outlier_baseline == "Trung vị (Median)":
        baselines = result.groupby("channel_id")["view_count"].transform("median")
    else:
        baselines = result.groupby("channel_id")["view_count"].transform("mean")

    result["channel_baseline_views"] = baselines
    result["outlier_score"] = result.apply(
        lambda row: (row["view_count"] / row["channel_baseline_views"])
        if row["channel_baseline_views"] > 0
        else 0.0,
        axis=1,
    )
    return result


def build_monthly_breakdown(
    df: pd.DataFrame,
    rpm_min: float,
    rpm_max: float,
    exchange_rate: float,
    apply_tax: bool,
    tax_pct: float,
) -> pd.DataFrame:
    """Aggregate video metrics by upload month (YYYY-MM)."""
    if df.empty:
        return pd.DataFrame()

    net_factor = (1.0 - tax_pct / 100.0) if apply_tax else 1.0

    monthly = (
        df.groupby("month", as_index=False)
        .agg(
            video_count=("video_id", "count"),
            total_views=("view_count", "sum"),
            avg_views=("view_count", "mean"),
        )
        .sort_values("month", ascending=True)
        .reset_index(drop=True)
    )

    monthly["avg_views"] = monthly["avg_views"].round(0).astype(int)
    monthly["rev_usd_min"] = (monthly["total_views"] / 1000.0) * rpm_min
    monthly["rev_usd_max"] = (monthly["total_views"] / 1000.0) * rpm_max
    monthly["rev_vnd_min"] = monthly["rev_usd_min"] * exchange_rate * net_factor
    monthly["rev_vnd_max"] = monthly["rev_usd_max"] * exchange_rate * net_factor
    monthly["rev_vnd_mid"] = (monthly["rev_vnd_min"] + monthly["rev_vnd_max"]) / 2.0
    monthly["rev_usd_range"] = monthly.apply(
        lambda r: f"{format_usd(r['rev_usd_min'])} - {format_usd(r['rev_usd_max'])}",
        axis=1,
    )
    monthly["rev_vnd_range"] = monthly.apply(
        lambda r: f"{format_vnd(r['rev_vnd_min'])} - {format_vnd(r['rev_vnd_max'])} đ",
        axis=1,
    )
    return monthly


def build_monthly_chart(monthly_df: pd.DataFrame, tax_label: str) -> go.Figure:
    """Create interactive dual-axis Plotly bar chart for monthly views and estimated revenue."""
    fig = make_subplots(specs=[[{"secondary_y": True}]])

    customdata = list(
        zip(
            monthly_df["video_count"],
            monthly_df["rev_usd_range"],
            monthly_df["rev_vnd_range"],
        )
    )

    fig.add_trace(
        go.Bar(
            x=monthly_df["month"],
            y=monthly_df["total_views"],
            name="Tổng lượt xem",
            marker_color="#3B82F6",
            offsetgroup=0,
            customdata=customdata,
            hovertemplate=(
                "<b>Tháng %{x}</b><br>"
                "Số video: %{customdata[0]:,}<br>"
                "Tổng lượt xem: %{y:,.0f}<extra></extra>"
            ),
        ),
        secondary_y=False,
    )

    fig.add_trace(
        go.Bar(
            x=monthly_df["month"],
            y=monthly_df["rev_vnd_mid"],
            name=f"Doanh thu ước tính TB (VNĐ - {tax_label})",
            marker_color="#10B981",
            offsetgroup=1,
            customdata=customdata,
            hovertemplate=(
                "<b>Tháng %{x}</b><br>"
                "Doanh thu USD: %{customdata[1]}<br>"
                f"Doanh thu VNĐ ({tax_label}): "
                "%{customdata[2]}<extra></extra>"
            ),
        ),
        secondary_y=True,
    )

    fig.update_layout(
        barmode="group",
        height=440,
        margin=dict(l=20, r=20, t=40, b=20),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        hovermode="x unified",
        xaxis=dict(title="Tháng đăng tải (YYYY-MM)", type="category"),
    )
    fig.update_yaxes(title_text="Tổng lượt xem", secondary_y=False, separatethousands=True)
    fig.update_yaxes(title_text=f"Doanh thu ước tính VNĐ ({tax_label})", secondary_y=True, separatethousands=True)
    return fig


def sanitize_filename_part(text: str) -> str:
    """Create a safe short filename suffix from channel inputs."""
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_")
    return slug[:40] or "youtube"


def main() -> None:
    st.title("📊 YouTube Channel Revenue Scout")
    st.caption(
        "Quét toàn bộ lịch sử video kênh YouTube (All-Time) bằng YouTube Data API v3 "
        "(tối ưu Quota, không dùng search.list), tính Outlier Score & ước tính doanh thu AdSense realtime."
    )

    # --- Sidebar Configuration ---
    with st.sidebar:
        st.header("⚙️ Cấu hình")

        sidebar_api_key = st.text_input(
            "YouTube Data API v3 Key",
            type="password",
            placeholder="AIzaSy...",
            help="Nhập trực tiếp hoặc thiết lập biến môi trường / file .env / st.secrets với tên YOUTUBE_API_KEY.",
        )
        api_key, key_source = resolve_api_key(sidebar_api_key)
        if api_key:
            st.caption(f"🔑 Nguồn API Key: **{key_source}**")
        else:
            st.warning("Chưa có `YOUTUBE_API_KEY`. Hãy nhập key ở trên hoặc cấu hình `.env` / `st.secrets`.")

        st.divider()

        raw_channels = st.text_area(
            "Kênh YouTube (1 hoặc nhiều kênh)",
            placeholder="@KhonNhuCho\n@whatdatanew\nhttps://www.youtube.com/@KhonNhuCho/shorts",
            height=105,
            help="Hỗ trợ Handle (@...), URL kênh, hoặc Channel ID (UC...). Ngăn cách bằng xuống dòng hoặc dấu phẩy.",
        )

        filter_type = st.radio(
            "Bộ lọc loại video",
            options=FILTER_OPTIONS,
            index=2,
        )

        col_btn1, col_btn2 = st.columns([3, 2])
        with col_btn1:
            scan_clicked = st.button("🚀 Quét kênh", type="primary", use_container_width=True)
        with col_btn2:
            if st.button("🔄 Xóa cache", use_container_width=True, help="Xóa cache API 1 giờ để lấy dữ liệu mới nhất"):
                st.cache_data.clear()
                st.toast("Đã xóa cache API!", icon="🧹")

        st.divider()
        st.subheader("💰 Tham số tính doanh thu (Realtime)")

        rpm_min = st.number_input(
            "RPM Min ($ / 1,000 views)",
            min_value=0.0,
            value=0.025,
            step=0.005,
            format="%.4f",
        )
        rpm_max = st.number_input(
            "RPM Max ($ / 1,000 views)",
            min_value=0.0,
            value=0.035,
            step=0.005,
            format="%.4f",
        )
        if rpm_min > rpm_max:
            st.warning("RPM Min đang lớn hơn RPM Max. Hệ thống tự động hoán đổi khi tính toán.")
            effective_rpm_min, effective_rpm_max = rpm_max, rpm_min
        else:
            effective_rpm_min, effective_rpm_max = rpm_min, rpm_max

        exchange_rate = st.number_input(
            "Tỷ giá USD -> VNĐ",
            min_value=1.0,
            value=26000.0,
            step=500.0,
            format="%.0f",
        )

        apply_tax = st.toggle("Trừ thuế TNCN + VAT vào thực nhận VNĐ", value=True)
        tax_pct = st.number_input(
            "Thuế TNCN + VAT (%)",
            min_value=0.0,
            max_value=100.0,
            value=7.0,
            step=0.5,
            format="%.1f",
            disabled=not apply_tax,
        )

    # Persist active scan targets in session_state so UI slider/RPM edits recalculate without resetting
    if scan_clicked:
        targets = parse_channel_inputs(raw_channels)
        if not targets:
            st.error("Vui lòng nhập ít nhất 1 kênh YouTube (Handle, URL hoặc Channel ID).")
            st.stop()
        if not api_key:
            st.error("Vui lòng cung cấp `YOUTUBE_API_KEY` trước khi quét kênh.")
            st.stop()
        st.session_state["active_targets"] = targets
        st.session_state["has_scanned"] = True

    if not st.session_state.get("has_scanned"):
        st.info(
            "👈 Nhập **YOUTUBE_API_KEY** và danh sách **Kênh YouTube** ở thanh bên trái, sau đó bấm **🚀 Quét kênh** để bắt đầu."
        )
        with st.expander("💡 Mẹo tối ưu Quota miễn phí (10,000 units/ngày)"):
            st.markdown(
                "- Ứng dụng không dùng `search.list` (100 units/lần).\n"
                "- Luồng chuẩn: `channels.list` (1 unit) → `playlistItems.list` (1 unit/50 video) → `videos.list` (1 unit/50 video).\n"
                "- Ví dụ: Quét kênh 1,000 video chỉ tốn **~41 units** (khoảng 0.4% hạn mức ngày) và được cache **60 phút**."
            )
        return

    targets: list[str] = st.session_state["active_targets"]

    if not api_key:
        st.error("Chưa có `YOUTUBE_API_KEY`. Vui lòng nhập key ở Sidebar.")
        return

    # --- Fetch (from @st.cache_data or live YouTube API) ---
    channel_metas: list[dict] = []
    all_videos: list[dict] = []
    total_quota_used = 0
    total_scanned_raw = 0
    errors: list[str] = []

    with st.spinner("Đang tải dữ liệu video từ YouTube Data API v3 (hoặc đọc từ cache 1h)..."):
        for target in targets:
            try:
                res = cached_scan_channel(api_key, target, filter_type)
                channel_metas.append(res["channel_meta"])
                all_videos.extend(res["videos"])
                total_quota_used += res["quota_used"]
                total_scanned_raw += res["total_scanned"]
            except (YouTubeAPIError, ValueError) as exc:
                errors.append(f"**{target}**: {exc}")

    for err in errors:
        st.error(err)

    if not channel_metas:
        return

    # Channel overview strip
    if len(channel_metas) == 1:
        meta = channel_metas[0]
        c_avatar, c_info = st.columns([1, 11])
        with c_avatar:
            if meta.get("channel_thumbnail"):
                st.image(meta["channel_thumbnail"], width=72)
        with c_info:
            st.subheader(f"{meta['channel_title']} ({meta['channel_handle']})")
            st.caption(
                f"Channel ID: `{meta['channel_id']}` | "
                f"Subscribers: **{meta['subscriber_count']:,}** | "
                f"Video khớp bộ lọc: **{len(all_videos):,}** / {total_scanned_raw:,} video đã quét | "
                f"Quota API lượt quét này: **{total_quota_used} units**"
            )
    else:
        st.subheader(f"📡 Đang tổng hợp {len(channel_metas)} kênh YouTube")
        st.caption(
            f"Video khớp bộ lọc: **{len(all_videos):,}** / {total_scanned_raw:,} video đã quét | "
            f"Tổng Quota API lượt quét này: **{total_quota_used} units**"
        )

    if not all_videos:
        st.warning(f"Không có video nào khớp bộ lọc **{filter_type}**.")
        return

    # --- Compute Metrics & Tables ---
    tax_label = f"Sau thuế {tax_pct:g}%" if apply_tax else "Trước thuế"

    video_df = compute_video_metrics(
        videos=all_videos,
        rpm_min=effective_rpm_min,
        rpm_max=effective_rpm_max,
        exchange_rate=exchange_rate,
        apply_tax=apply_tax,
        tax_pct=tax_pct,
    )

    monthly_df = build_monthly_breakdown(
        df=video_df,
        rpm_min=effective_rpm_min,
        rpm_max=effective_rpm_max,
        exchange_rate=exchange_rate,
        apply_tax=apply_tax,
        tax_pct=tax_pct,
    )

    # --- All-Time KPI Cards ---
    st.markdown("### 🏆 TỔNG CỘNG ALL-TIME")
    total_videos = int(len(video_df))
    total_views = int(video_df["view_count"].sum())
    avg_views = total_views / total_videos if total_videos > 0 else 0
    total_usd_min = float(video_df["rev_usd_min"].sum())
    total_usd_max = float(video_df["rev_usd_max"].sum())
    total_vnd_min = float(video_df["rev_vnd_min"].sum())
    total_vnd_max = float(video_df["rev_vnd_max"].sum())

    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("Tổng video", f"{total_videos:,}")
    k2.metric("Tổng lượt xem", f"{total_views:,}")
    k3.metric("Trung bình view / video", f"{avg_views:,.0f}")
    k4.metric("Doanh thu (USD)", f"{format_usd(total_usd_min)} - {format_usd(total_usd_max)}")
    k5.metric(
        f"Doanh thu VNĐ ({tax_label})",
        f"{format_compact_vnd(total_vnd_min)} - {format_compact_vnd(total_vnd_max)}",
        help=f"{format_vnd(total_vnd_min)} - {format_vnd(total_vnd_max)} đ",
    )
    st.caption(
        f"Chi tiết tổng VNĐ ({tax_label}): **{format_vnd(total_vnd_min)} - {format_vnd(total_vnd_max)} đ** "
        f"(RPM `{effective_rpm_min:.4f}` – `{effective_rpm_max:.4f}`, Tỷ giá `{exchange_rate:,.0f}` đ/USD)"
    )

    # Multi-channel summary breakdown if > 1 channel
    if len(channel_metas) > 1:
        with st.expander("📋 Tổng hợp nhanh theo từng kênh", expanded=True):
            per_channel = (
                video_df.groupby(["channel_title", "channel_handle"], as_index=False)
                .agg(
                    video_count=("video_id", "count"),
                    total_views=("view_count", "sum"),
                    avg_views=("view_count", "mean"),
                    rev_usd_min=("rev_usd_min", "sum"),
                    rev_usd_max=("rev_usd_max", "sum"),
                    rev_vnd_min=("rev_vnd_min", "sum"),
                    rev_vnd_max=("rev_vnd_max", "sum"),
                )
                .sort_values("total_views", ascending=False)
            )
            per_channel["avg_views"] = per_channel["avg_views"].round(0).astype(int)
            per_channel["Doanh thu (USD)"] = per_channel.apply(
                lambda r: f"{format_usd(r['rev_usd_min'])} - {format_usd(r['rev_usd_max'])}", axis=1
            )
            per_channel[f"Doanh thu VNĐ ({tax_label})"] = per_channel.apply(
                lambda r: f"{format_vnd(r['rev_vnd_min'])} - {format_vnd(r['rev_vnd_max'])} đ", axis=1
            )
            st.dataframe(
                per_channel[
                    ["channel_title", "channel_handle", "video_count", "total_views", "avg_views", "Doanh thu (USD)", f"Doanh thu VNĐ ({tax_label})"]
                ].rename(
                    columns={
                        "channel_title": "Kênh",
                        "channel_handle": "Handle",
                        "video_count": "Số video",
                        "total_views": "Tổng lượt xem",
                        "avg_views": "TB view / video",
                    }
                ),
                use_container_width=True,
                hide_index=True,
            )

    # --- Section 2: Monthly Breakdown & Chart ---
    st.divider()
    st.markdown("### 📅 Thống Kê Theo Tháng (Monthly Breakdown)")

    fig = build_monthly_chart(monthly_df, tax_label)
    st.plotly_chart(fig, use_container_width=True)

    monthly_display = monthly_df.sort_values("month", ascending=False).copy()
    monthly_table = monthly_display[
        ["month", "video_count", "total_views", "avg_views", "rev_usd_range", "rev_vnd_range"]
    ].rename(
        columns={
            "month": "Tháng (YYYY-MM)",
            "video_count": "Số video đăng",
            "total_views": "Tổng lượt xem",
            "avg_views": "Trung bình view / video",
            "rev_usd_range": "Doanh thu ước tính (USD)",
            "rev_vnd_range": f"Doanh thu ước tính (VNĐ - {tax_label})",
        }
    )

    st.dataframe(
        monthly_table,
        use_container_width=True,
        hide_index=True,
        column_config={
            "Số video đăng": st.column_config.NumberColumn(format="%d"),
            "Tổng lượt xem": st.column_config.NumberColumn(format="%,d"),
            "Trung bình view / video": st.column_config.NumberColumn(format="%,d"),
        },
    )

    file_suffix = sanitize_filename_part("_".join(targets))
    monthly_export_df = monthly_display[
        [
            "month",
            "video_count",
            "total_views",
            "avg_views",
            "rev_usd_min",
            "rev_usd_max",
            "rev_vnd_min",
            "rev_vnd_max",
        ]
    ].rename(
        columns={
            "month": "Thang_YYYY_MM",
            "video_count": "So_video_dang",
            "total_views": "Tong_luot_xem",
            "avg_views": "Trung_binh_view_video",
            "rev_usd_min": "Doanh_thu_USD_Min",
            "rev_usd_max": "Doanh_thu_USD_Max",
            "rev_vnd_min": "Doanh_thu_VND_Min",
            "rev_vnd_max": "Doanh_thu_VND_Max",
        }
    )
    st.download_button(
        label="⬇️ Export CSV Bảng Tháng",
        data=monthly_export_df.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"monthly_stats_{file_suffix}.csv",
        mime="text/csv",
    )

    # --- Section 3: Detailed Video Table ---
    st.divider()
    st.markdown("### 🎬 Bảng Chi Tiết Video")

    col_opt1, col_opt2, col_opt3 = st.columns([2, 2, 3])
    with col_opt1:
        sort_choice = st.selectbox(
            "Sắp xếp video theo",
            options=[
                "Ngày đăng mới nhất",
                "Lượt xem cao nhất",
                "Outlier Score cao nhất",
                "Thời lượng dài nhất",
            ],
            index=0,
        )
    with col_opt2:
        outlier_baseline = st.selectbox(
            "Chuẩn tính Outlier Score",
            options=["Trung bình kênh (Mean)", "Trung vị (Median)"],
            index=0,
            help="Outlier Score = Lượt xem video / Giá trị chuẩn của chính kênh đó.",
        )
    with col_opt3:
        search_title = st.text_input(
            "Tìm kiếm theo tiêu đề video",
            placeholder="Nhập từ khóa tiêu đề...",
        )

    filtered_video_df = apply_outlier_scores(video_df, outlier_baseline)
    if search_title.strip():
        filtered_video_df = filtered_video_df[
            filtered_video_df["title"].str.contains(search_title.strip(), case=False, na=False)
        ]

    if sort_choice == "Lượt xem cao nhất":
        filtered_video_df = filtered_video_df.sort_values("view_count", ascending=False)
    elif sort_choice == "Outlier Score cao nhất":
        filtered_video_df = filtered_video_df.sort_values("outlier_score", ascending=False)
    elif sort_choice == "Thời lượng dài nhất":
        filtered_video_df = filtered_video_df.sort_values("duration_seconds", ascending=False)
    else:
        filtered_video_df = filtered_video_df.sort_values("published_dt", ascending=False)

    st.caption(f"Đang hiển thị **{len(filtered_video_df):,}** / {len(video_df):,} video.")

    display_cols = [
        "thumbnail_url",
        "published_date",
        "title",
        "duration_seconds",
        "view_count",
        "outlier_score",
        "rev_vnd_range",
        "video_url",
    ]
    if len(channel_metas) > 1:
        display_cols.insert(1, "channel_title")

    rename_map = {
        "thumbnail_url": "Thumbnail",
        "channel_title": "Kênh",
        "published_date": "Ngày đăng",
        "title": "Tiêu đề",
        "duration_seconds": "Thời lượng (giây)",
        "view_count": "Lượt xem",
        "outlier_score": "Outlier Score (x)",
        "rev_vnd_range": f"Doanh thu ước tính ({tax_label})",
        "video_url": "Link YouTube",
    }

    st.dataframe(
        filtered_video_df[display_cols].rename(columns=rename_map),
        use_container_width=True,
        hide_index=True,
        height=560,
        column_config={
            "Thumbnail": st.column_config.ImageColumn("Thumbnail", width="small"),
            "Thời lượng (giây)": st.column_config.NumberColumn(format="%d s"),
            "Lượt xem": st.column_config.NumberColumn(format="%,d"),
            "Outlier Score (x)": st.column_config.NumberColumn(format="%.2fx"),
            "Link YouTube": st.column_config.LinkColumn("Link YouTube", display_text="Xem trên YT"),
        },
    )

    video_export_df = filtered_video_df[
        [
            "channel_title",
            "channel_handle",
            "video_id",
            "published_date",
            "published_at",
            "title",
            "duration_seconds",
            "is_short",
            "view_count",
            "outlier_score",
            "rev_usd_min",
            "rev_usd_max",
            "rev_vnd_min",
            "rev_vnd_max",
            "video_url",
            "thumbnail_url",
        ]
    ].rename(
        columns={
            "channel_title": "Kenh",
            "channel_handle": "Handle",
            "video_id": "Video_ID",
            "published_date": "Ngay_dang",
            "published_at": "Published_At_UTC",
            "title": "Tieu_de",
            "duration_seconds": "Thoi_luong_giay",
            "is_short": "La_Shorts_180s",
            "view_count": "Luot_xem",
            "outlier_score": "Outlier_Score",
            "rev_usd_min": "Doanh_thu_USD_Min",
            "rev_usd_max": "Doanh_thu_USD_Max",
            "rev_vnd_min": "Doanh_thu_VND_Min",
            "rev_vnd_max": "Doanh_thu_VND_Max",
            "video_url": "Link_YouTube",
            "thumbnail_url": "Thumbnail_URL",
        }
    )

    st.download_button(
        label="⬇️ Export CSV Chi Tiết Video",
        data=video_export_df.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"video_details_{file_suffix}.csv",
        mime="text/csv",
    )


if __name__ == "__main__":
    main()

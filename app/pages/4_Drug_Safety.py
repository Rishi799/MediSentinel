"""Explore local openFDA labels, report counts and stored reporting signals."""

from urllib.parse import urlencode

import altair as alt
import pandas as pd
import streamlit as st
from pymongo.errors import PyMongoError

from app import session, ui
from ingestion import mongo_queries
from medisentinel import db

conn = session.require_login()
ui.page_header("Surveillance", "Drug safety data",
               "Explore openFDA label evidence, adverse-event reporting patterns and stored signals.")

reports_tab, labels_tab, signals_tab = st.tabs(
    ["Report activity", "Drug labels", "Adverse-reaction signals"], key="drug_data_tab", on_change="rerun",
)


@st.cache_data(ttl=600, show_spinner=False)
def mongo_overview():
    return mongo_queries.collection_counts(), mongo_queries.top_reactions(10), mongo_queries.top_reported_drugs(10)


@st.cache_data(ttl=600, max_entries=48, show_spinner=False)
def label_search(text):
    return mongo_queries.find_labels(text, limit=12)


@st.cache_data(ttl=600, max_entries=48, show_spinner=False)
def drug_reactions(drug):
    return mongo_queries.reactions_for_drug(drug, 8)


def bar_chart(rows, field, color):
    data = pd.DataFrame(rows).rename(columns={"_id": field, "report_count": "Mentions"})
    data[field] = data[field].astype(str).str.strip()
    chart = (
        alt.Chart(data)
        .mark_bar(color=color, cornerRadiusEnd=4, height=16)
        .encode(
            y=alt.Y(f"{field}:N", sort="-x", title=None, axis=alt.Axis(labelLimit=210)),
            x=alt.X("Mentions:Q", axis=alt.Axis(gridColor="#e6eef2", tickMinStep=1)),
            tooltip=[alt.Tooltip(f"{field}:N"), alt.Tooltip("Mentions:Q", format=",")],
        )
        .properties(height=max(145, 25 * len(data)))
        .configure_view(stroke=None)
    )
    st.altair_chart(chart, width="stretch", alt=f"Most frequently mentioned entries by {field.lower()}")


def show_report_activity():
    try:
        counts, reactions, drugs = mongo_overview()
    except PyMongoError:
        st.warning("The openFDA data store is temporarily unavailable.")
        return
    safety_count = conn.execute("SELECT count(*) AS total FROM Adverse_Signal").fetchone()["total"]
    ui.kpi_grid([
        ("Drug labels", counts["labels"], "openFDA label database", "accent"),
        ("Adverse-event reports", counts["reports"], "Local openFDA report collection"),
        ("Adverse-reaction signals", safety_count, "Stored medicine–reaction pairs"),
    ])
    left, right = st.columns(2, gap="medium")
    for column, title, field, rows, color in (
        (left, "Most reported reactions", "Reaction", reactions, ui.CHART_TEAL),
        (right, "Most mentioned drugs", "Drug", drugs, ui.CHART_BLUE),
    ):
        with column:
            with st.container(border=True, key=f"panel_mongo_{field.lower()}"):
                st.subheader(title)
                if rows:
                    bar_chart(rows, field, color)
                else:
                    st.info("The local collection has no matching reports.")
    st.caption("Counts are mentions in the local reports. Report frequency does not establish incidence or causality.")


def label_name(label):
    fda = label.get("openfda") or {}
    brand = ", ".join((fda.get("brand_name") or [])[:2])
    generic = ", ".join((fda.get("generic_name") or [])[:2])
    manufacturer = ", ".join((fda.get("manufacturer_name") or [])[:1])
    return " · ".join(filter(None, (brand.title() or generic.title() or "Drug label", manufacturer)))


def show_labels():
    with st.container(border=True, key="panel_label_search"):
        st.subheader("Drug label lookup")
        text = st.text_input("Brand or generic name", placeholder="For example, ibuprofen",
                             icon=":material/search:").strip()
        if not text:
            st.caption("Enter the first letters of a medicine’s brand or generic name.")
            return
        try:
            labels = label_search(text)
        except PyMongoError:
            st.warning("The openFDA data store is temporarily unavailable.")
            return
        if not labels:
            st.info("No drug label in the local collection matches this search.")
            return
        options = {index: label for index, label in enumerate(labels)}
        index = st.selectbox("Drug label", list(options),
                             format_func=lambda value: f"{label_name(labels[value])} · {value + 1}")
        label = options[index]

    label_col, reports_col = st.columns([1.45, 1], gap="medium")
    with label_col:
        with st.container(border=True, key="panel_label_evidence"):
            st.subheader(label_name(label))
            fda = label.get("openfda") or {}
            generic_names = fda.get("generic_name") or []
            metadata = [", ".join(generic_names[:2]), ", ".join((fda.get("pharm_class_epc") or [])[:2])]
            if any(metadata):
                st.caption(" · ".join(filter(None, metadata)))
            for field, title in (("boxed_warning", "Boxed warning"),
                                 ("drug_interactions", "Drug interactions"),
                                 ("contraindications", "Contraindications")):
                content = label.get(field) or []
                if content:
                    with st.expander(title, expanded=field == "drug_interactions"):
                        st.text("\n\n".join(content), width="stretch")
            if label_id := label.get("_id"):
                params = urlencode({"search": f'id:"{label_id}"', "limit": 1})
                st.link_button("Open source label", f"https://api.fda.gov/drug/label.json?{params}",
                               icon=":material/open_in_new:")
    with reports_col:
        with st.container(border=True, key="panel_drug_report_activity"):
            st.subheader("Reported reactions")
            if not generic_names:
                st.caption("This label has no generic name for matching the local reports.")
            else:
                try:
                    matches = drug_reactions(generic_names[0])
                except PyMongoError:
                    st.warning("Report data is temporarily unavailable.")
                else:
                    if matches:
                        bar_chart(matches, "Reaction", ui.CHART_TEAL)
                    else:
                        st.info("No matching reactions in the local reports.")


def show_signals():
    with st.container(border=True, key="panel_signal_registry"):
        st.subheader("Signal registry")
        search_col, count_col = st.columns([2, 1])
        search = search_col.text_input("Medicine or reaction", placeholder="Search signal records",
                                       icon=":material/search:")
        min_reports = count_col.number_input("Minimum report count", min_value=0, value=0, step=1)
        rows = db.list_signals(conn, limit=100, search=search, min_reports=min_reports or None)
        if not rows:
            st.info("No stored signals match these filters.")
            return
        frame = pd.DataFrame(rows)
        frame[["prr", "ror"]] = frame[["prr", "ror"]].apply(pd.to_numeric)
        st.dataframe(
            frame, hide_index=True, width="stretch", row_height=36, alt="Filtered adverse-reaction signals",
            column_config={
                "medication": "Medicine", "reaction_term": "Reaction",
                "report_count": st.column_config.NumberColumn("Reports", format="%d"),
                "prr": st.column_config.NumberColumn("PRR", format="%.2f", help="Proportional reporting ratio"),
                "ror": st.column_config.NumberColumn("ROR", format="%.2f", help="Reporting odds ratio"),
            },
        )
        st.caption("Showing up to 100 matches, ranked by PRR. PRR and ROR describe reporting disproportionality.")


for tab, render in ((reports_tab, show_report_activity), (labels_tab, show_labels), (signals_tab, show_signals)):
    if tab.open:
        with tab:
            render()

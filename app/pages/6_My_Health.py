"""My health: the patient's own view (read only).

A patient signs in as pt_<patient_id>. Row-Level Security in PostgreSQL returns only
their own rows, so no query on this page needs a WHERE patient_id filter, and the
clinical columns override_reason and risk_score are not granted to patients at all.
"""

from html import escape

import streamlit as st

from app import session, ui
from medisentinel import constants, db

conn = session.require_role("patient")
profile = db.patient_profile(conn, db.my_patient_id(conn))
if profile is None:
    st.error("No patient record is linked to this login. Please contact the hospital.", icon=":material/error:")
    st.stop()

alerts = db.my_alerts(conn)
active = [a for a in alerts if not a["overridden"]]
prescriptions = db.my_prescriptions(conn)

ui.welcome(f"Hello, {profile['full_name'].split()[0]}",
           "Your record as the hospital sees it. Only you and your care team can open it.",
           "Private to you")

k1, k2, k3, k4 = st.columns(4)
with k1:
    ui.kpi("Active medicines", len(profile["active_medicines"]), "From active prescriptions", "pill")
with k2:
    ui.kpi("Prescriptions", len(prescriptions), "All time", "file")
with k3:
    ui.kpi("Safety alerts", len(active), "Still open", "alert",
           tone="danger" if any(a["severity"] == "MAJOR" for a in active) else "")
with k4:
    ui.kpi("Allergies", len(profile["allergies"]), "Checked on every prescription", "shield")

st.write("")
left, right = st.columns([1, 1.5], gap="medium")

with left:
    with st.container(border=True, key="card_1"):
        ui.card_title("My profile")
        gender = constants.GENDERS.get(profile["gender"], profile["gender"] or "-")
        st.markdown(
            f'<div class="ms-profile-head"><div class="ms-avatar">{ui.initials(profile["full_name"])}</div>'
            f'<div><div class="ms-profile-name">{escape(profile["full_name"])}</div>'
            f'<div class="ms-profile-meta">Patient #{profile["patient_id"]} · born '
            f'{profile["date_of_birth"]:%d %b %Y}</div></div></div>'
            f'<div class="ms-facts">'
            f'<div class="ms-fact"><div class="ms-fact-k">Age</div><div class="ms-fact-v">'
            f'{ui.age_of(profile["date_of_birth"])} years</div></div>'
            f'<div class="ms-fact"><div class="ms-fact-k">Gender</div><div class="ms-fact-v">{escape(gender)}</div></div>'
            f'<div class="ms-fact"><div class="ms-fact-k">Kidney function</div><div class="ms-fact-v">'
            f'{escape((profile["renal_function"] or "-").capitalize())}</div></div>'
            f'<div class="ms-fact"><div class="ms-fact-k">Liver function</div><div class="ms-fact-v">'
            f'{escape((profile["hepatic_function"] or "-").capitalize())}</div></div></div>',
            unsafe_allow_html=True)
        ui.label("Conditions")
        ui.chips(profile["conditions"])
        ui.label("Allergies")
        ui.chips([f"{a['substance']} · {a['reaction']}" if a["reaction"] else a["substance"]
                  for a in profile["allergies"]], warn=True, empty="No known allergies")
        ui.label("Medicines I take now")
        ui.chips([f"{m['name']} {m['dose'] or ''}".strip() for m in profile["active_medicines"]],
                 empty="No active medicines")

with right:
    with st.container(border=True, key="card_2"):
        ui.card_title("Safety alerts on my medicines",
                      "Raised automatically by the hospital database when a prescription was saved.")
        if not alerts:
            ui.empty_state("check", "All clear", "No safety checks have flagged your medicines.")
        else:
            ui.alert_list(alerts, meta=lambda a: f"{a['created_at']:%d %b %Y}" + (
                " · reviewed by your doctor" if a["overridden"] else " · please discuss with your doctor"))

    with st.container(border=True, key="card_3"):
        ui.card_title("My prescriptions")
        if not prescriptions:
            ui.empty_state("file", "No prescriptions yet")
        else:
            ui.table([{**p, "prescribed_date": f"{p['prescribed_date']:%d %b %Y}",
                       "status": p["status"].capitalize()} for p in prescriptions],
                     [("prescribed_date", "Date", ""), ("doctor", "Doctor", "strong"),
                      ("medicines", "Medicines", ""), ("status", "Status", "")])

st.caption("This page is read only. To change anything in your record, speak to your doctor.")

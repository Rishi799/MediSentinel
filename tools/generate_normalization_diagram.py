"""Generate high-resolution normalization conversion diagram (1NF -> 2NF -> 3NF)."""

import os
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Arrow

def generate_diagram(output_path: str):
    fig = plt.figure(figsize=(19, 11), dpi=300)
    ax = fig.add_subplot(111)
    ax.set_xlim(0, 19)
    ax.set_ylim(0, 11)
    ax.axis('off')

    # Background canvas
    fig.patch.set_facecolor('#0f172a')  # Slate 900
    ax.set_facecolor('#0f172a')

    # Title Banner
    ax.text(9.5, 10.4, "DATABASE NORMALIZATION WORKFLOW: 1NF → 2NF → 3NF",
            fontsize=20, fontweight='bold', color='#f8fafc', ha='center', va='center', fontfamily='sans-serif')
    ax.text(9.5, 9.95, "MediSentinel System · Step-by-Step Resolution of Partial & Transitive Functional Dependencies",
            fontsize=11, color='#94a3b8', ha='center', va='center', fontfamily='sans-serif')

    # Column Boundaries
    # Col 1: 1NF (x: 0.6 to 5.4)
    # Col 2: 2NF (x: 6.8 to 11.6)
    # Col 3: 3NF (x: 13.0 to 18.4)

    # ---------------- 1NF SECTION ----------------
    # 1NF Header Card
    box_1nf_hdr = FancyBboxPatch((0.6, 8.8), 4.8, 0.75, boxstyle="round,pad=0.08,rounding_size=0.15",
                                 ec="#ef4444", fc="#1e293b", lw=2)
    ax.add_patch(box_1nf_hdr)
    ax.text(3.0, 9.3, "STEP 1: FIRST NORMAL FORM (1NF)", fontsize=11, fontweight='bold', color='#f87171', ha='center')
    ax.text(3.0, 8.98, "Atomic values · Repeating groups separated", fontsize=8.5, color='#cbd5e1', ha='center')

    # 1NF Relations
    # Relation 1: PRESCRIPTION_LINE (Composite Key Problem)
    box_p_line = FancyBboxPatch((0.6, 3.6), 4.8, 4.8, boxstyle="round,pad=0.08,rounding_size=0.15",
                                ec="#ef4444", fc="#182234", lw=1.5)
    ax.add_patch(box_p_line)
    
    # Header inside
    hdr_fill1 = FancyBboxPatch((0.65, 7.8), 4.7, 0.55, boxstyle="round,pad=0.04,rounding_size=0.08",
                               ec="none", fc="#7f1d1d")
    ax.add_patch(hdr_fill1)
    ax.text(3.0, 8.08, "PRESCRIPTION_LINE", fontsize=11, fontweight='bold', color='#fef2f2', ha='center')

    text_1nf_body = (
        "Composite Primary Key:\n"
        "  • (prescription_id, med_id)\n\n"
        "Non-Key Attributes:\n"
        "  • prescribed_date, status\n"
        "  • patient_id, full_name, dob, gender,\n"
        "    renal_function, hepatic_function\n"
        "  • doctor_id, doctor_name, specialty\n"
        "  • med_name, generic_name, rxcui, drug_class\n"
        "  • dose, frequency, start_date, end_date\n\n"
        "⚠ FLAWS & REDUNDANCY (Partial FDs):\n"
        "  1. prescription_id → patient & doctor info\n"
        "  2. med_id → medicine & drug class info\n"
        "  → Severe Insert, Update & Delete anomalies!"
    )
    ax.text(0.85, 7.6, text_1nf_body, fontsize=8.2, color='#e2e8f0', va='top', fontfamily='monospace')

    # Atomic auxiliary relations
    box_aux1 = FancyBboxPatch((0.6, 2.1), 4.8, 1.25, boxstyle="round,pad=0.08,rounding_size=0.15",
                              ec="#64748b", fc="#1e293b", lw=1.2)
    ax.add_patch(box_aux1)
    ax.text(3.0, 3.05, "PATIENT_CONDITION", fontsize=9.5, fontweight='bold', color='#38bdf8', ha='center')
    ax.text(3.0, 2.55, "PK: (patient_id, condition_name)\n[Already Atomic & Key-only]",
            fontsize=8, color='#cbd5e1', ha='center')

    box_aux2 = FancyBboxPatch((0.6, 0.6), 4.8, 1.25, boxstyle="round,pad=0.08,rounding_size=0.15",
                              ec="#64748b", fc="#1e293b", lw=1.2)
    ax.add_patch(box_aux2)
    ax.text(3.0, 1.55, "ALLERGY", fontsize=9.5, fontweight='bold', color='#38bdf8', ha='center')
    ax.text(3.0, 1.0, "PK: (patient_id, med_id)\nAttributes: reaction\n[Independent entity - Already 2NF]",
            fontsize=8, color='#cbd5e1', ha='center')


    # ---------------- 2NF SECTION ----------------
    # 2NF Header Card
    box_2nf_hdr = FancyBboxPatch((6.8, 8.8), 4.8, 0.75, boxstyle="round,pad=0.08,rounding_size=0.15",
                                 ec="#f59e0b", fc="#1e293b", lw=2)
    ax.add_patch(box_2nf_hdr)
    ax.text(9.2, 9.3, "STEP 2: SECOND NORMAL FORM (2NF)", fontsize=11, fontweight='bold', color='#fbbf24', ha='center')
    ax.text(9.2, 8.98, "Remove Partial Dependencies (Split Composite Key)", fontsize=8.5, color='#cbd5e1', ha='center')

    # 2NF Relation 1: PRESCRIPTION
    box_2nf_rx = FancyBboxPatch((6.8, 5.0), 4.8, 3.4, boxstyle="round,pad=0.08,rounding_size=0.15",
                                ec="#f59e0b", fc="#182234", lw=1.5)
    ax.add_patch(box_2nf_rx)
    hdr_fill2 = FancyBboxPatch((6.85, 7.85), 4.7, 0.5, boxstyle="round,pad=0.04,rounding_size=0.08",
                               ec="none", fc="#78350f")
    ax.add_patch(hdr_fill2)
    ax.text(9.2, 8.1, "PRESCRIPTION (in 2NF)", fontsize=10.5, fontweight='bold', color='#fef3c7', ha='center')

    text_2nf_rx = (
        "PK: prescription_id (Single key)\n"
        "Attributes:\n"
        "  • prescribed_date, status\n"
        "  • patient_id, full_name, dob, gender,\n"
        "    renal_function, hepatic_function\n"
        "  • doctor_id, doctor_name, specialty\n\n"
        "⚠ REMAINING ANOMALY (Transitive FDs):\n"
        "  • prescription_id → patient_id → (patient info)\n"
        "  • prescription_id → doctor_id → (doctor info)"
    )
    ax.text(7.05, 7.7, text_2nf_rx, fontsize=8.2, color='#e2e8f0', va='top', fontfamily='monospace')

    # 2NF Relation 2: MEDICATION (Fully isolated from composite key!)
    box_2nf_med = FancyBboxPatch((6.8, 2.7), 4.8, 2.05, boxstyle="round,pad=0.08,rounding_size=0.15",
                                 ec="#10b981", fc="#182234", lw=1.5)
    ax.add_patch(box_2nf_med)
    hdr_fill_med = FancyBboxPatch((6.85, 4.25), 4.7, 0.45, boxstyle="round,pad=0.04,rounding_size=0.08",
                                  ec="none", fc="#064e3b")
    ax.add_patch(hdr_fill_med)
    ax.text(9.2, 4.48, "MEDICATION (✓ 2NF & ✓ 3NF)", fontsize=10, fontweight='bold', color='#d1fae5', ha='center')
    text_2nf_med = (
        "PK: med_id  (Alt Key: rxcui)\n"
        "Attributes:\n"
        "  • name, generic_name, drug_class\n"
        "✓ No partial dependency\n"
        "✓ No transitive dependency"
    )
    ax.text(7.05, 4.15, text_2nf_med, fontsize=8.2, color='#e2e8f0', va='top', fontfamily='monospace')

    # 2NF Relation 3: PRESCRIPTION_ITEM
    box_2nf_item = FancyBboxPatch((6.8, 0.6), 4.8, 1.85, boxstyle="round,pad=0.08,rounding_size=0.15",
                                  ec="#10b981", fc="#182234", lw=1.5)
    ax.add_patch(box_2nf_item)
    hdr_fill_item = FancyBboxPatch((6.85, 1.95), 4.7, 0.45, boxstyle="round,pad=0.04,rounding_size=0.08",
                                   ec="none", fc="#064e3b")
    ax.add_patch(hdr_fill_item)
    ax.text(9.2, 2.18, "PRESCRIPTION_ITEM (✓ 2NF & ✓ 3NF)", fontsize=10, fontweight='bold', color='#d1fae5', ha='center')
    text_2nf_item = (
        "PK: (prescription_id, med_id)\n"
        "Attributes:\n"
        "  • dose, frequency, start_date, end_date\n"
        "✓ Fully dependent on BOTH keys"
    )
    ax.text(7.05, 1.85, text_2nf_item, fontsize=8.2, color='#e2e8f0', va='top', fontfamily='monospace')


    # ---------------- 3NF SECTION ----------------
    # 3NF Header Card
    box_3nf_hdr = FancyBboxPatch((13.0, 8.8), 5.4, 0.75, boxstyle="round,pad=0.08,rounding_size=0.15",
                                 ec="#10b981", fc="#1e293b", lw=2)
    ax.add_patch(box_3nf_hdr)
    ax.text(15.7, 9.3, "STEP 3: THIRD NORMAL FORM (3NF / BCNF)", fontsize=11, fontweight='bold', color='#34d399', ha='center')
    ax.text(15.7, 8.98, "Remove Transitive Dependencies · Final Clean Schema", fontsize=8.5, color='#cbd5e1', ha='center')

    # 3NF Relation 1: PATIENT
    box_3nf_pat = FancyBboxPatch((13.0, 6.4), 5.4, 2.05, boxstyle="round,pad=0.08,rounding_size=0.15",
                                 ec="#10b981", fc="#182234", lw=1.5)
    ax.add_patch(box_3nf_pat)
    hdr_3nf_pat = FancyBboxPatch((13.05, 7.95), 5.3, 0.45, boxstyle="round,pad=0.04,rounding_size=0.08",
                                 ec="none", fc="#064e3b")
    ax.add_patch(hdr_3nf_pat)
    ax.text(15.7, 8.18, "PATIENT TABLE", fontsize=10, fontweight='bold', color='#a7f3d0', ha='center')
    text_3nf_pat = (
        "PK: patient_id\n"
        "Attributes: full_name, date_of_birth, gender,\n"
        "            renal_function, hepatic_function\n"
        "✓ Patient exists independently of prescriptions\n"
        "✓ Age derived from DOB (No update anomalies)"
    )
    ax.text(13.25, 7.85, text_3nf_pat, fontsize=8.2, color='#e2e8f0', va='top', fontfamily='monospace')

    # 3NF Relation 2: DOCTOR
    box_3nf_doc = FancyBboxPatch((13.0, 4.3), 5.4, 1.85, boxstyle="round,pad=0.08,rounding_size=0.15",
                                 ec="#10b981", fc="#182234", lw=1.5)
    ax.add_patch(box_3nf_doc)
    hdr_3nf_doc = FancyBboxPatch((13.05, 5.7), 5.3, 0.4, boxstyle="round,pad=0.04,rounding_size=0.08",
                                 ec="none", fc="#064e3b")
    ax.add_patch(hdr_3nf_doc)
    ax.text(15.7, 5.92, "DOCTOR TABLE", fontsize=10, fontweight='bold', color='#a7f3d0', ha='center')
    text_3nf_doc = (
        "PK: doctor_id\n"
        "Attributes: full_name, specialty\n"
        "✓ Doctor info not duplicated on every prescription\n"
        "✓ doctor_id is determinant for specialty"
    )
    ax.text(13.25, 5.58, text_3nf_doc, fontsize=8.2, color='#e2e8f0', va='top', fontfamily='monospace')

    # 3NF Relation 3: PRESCRIPTION
    box_3nf_rx = FancyBboxPatch((13.0, 2.2), 5.4, 1.85, boxstyle="round,pad=0.08,rounding_size=0.15",
                                ec="#10b981", fc="#182234", lw=1.5)
    ax.add_patch(box_3nf_rx)
    hdr_3nf_rx = FancyBboxPatch((13.05, 3.6), 5.3, 0.4, boxstyle="round,pad=0.04,rounding_size=0.08",
                                ec="none", fc="#064e3b")
    ax.add_patch(hdr_3nf_rx)
    ax.text(15.7, 3.82, "PRESCRIPTION TABLE", fontsize=10, fontweight='bold', color='#a7f3d0', ha='center')
    text_3nf_rx = (
        "PK: prescription_id\n"
        "Foreign Keys: patient_id → PATIENT, doctor_id → DOCTOR\n"
        "Attributes: prescribed_date, status\n"
        "✓ Only directly dependent facts stored here!"
    )
    ax.text(13.25, 3.48, text_3nf_rx, fontsize=8.2, color='#e2e8f0', va='top', fontfamily='monospace')

    # Final summary box
    box_final = FancyBboxPatch((13.0, 0.6), 5.4, 1.35, boxstyle="round,pad=0.08,rounding_size=0.15",
                               ec="#38bdf8", fc="#0c4a6e", lw=1.5)
    ax.add_patch(box_final)
    ax.text(15.7, 1.55, "FINAL RESULT: ZERO ANOMALIES", fontsize=9.5, fontweight='bold', color='#bae6fd', ha='center')
    ax.text(15.7, 1.05, "✓ 11 Clean BCNF Relations in sql/schema.sql\n✓ No redundant storage · Complete Referent Integrity",
            fontsize=8, color='#f0f9ff', ha='center')


    # ---------------- CONNECTING ARROWS & ANNOTATIONS ----------------
    # Arrow 1: 1NF -> 2NF
    ax.annotate("", xy=(6.65, 6.8), xytext=(5.55, 6.8),
                arrowprops=dict(facecolor='#f59e0b', edgecolor='#f59e0b', width=3, headwidth=10))
    ax.text(6.1, 7.15, "SPLIT PARTIAL\nDEPENDENCIES", fontsize=8, fontweight='bold', color='#fbbf24', ha='center')

    # Arrow 2: 2NF -> 3NF
    ax.annotate("", xy=(12.85, 6.8), xytext=(11.75, 6.8),
                arrowprops=dict(facecolor='#10b981', edgecolor='#10b981', width=3, headwidth=10))
    ax.text(12.3, 7.15, "REMOVE TRANSITIVE\nDEPENDENCIES", fontsize=8, fontweight='bold', color='#34d399', ha='center')

    plt.tight_layout()
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    plt.savefig(output_path, dpi=300, facecolor=fig.get_facecolor(), edgecolor='none')
    plt.close()
    print(f"Diagram successfully generated at: {output_path}")

if __name__ == "__main__":
    generate_diagram("docs/normalization_1nf_to_3nf.png")

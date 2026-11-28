import { Component } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { requestSpeech } from "@ar_tts/components/floating_player/floating_player";

function htmlToText(html) {
    const parsed = new DOMParser().parseFromString(html || "", "text/html");
    for (const breakElement of parsed.body.querySelectorAll("br")) {
        breakElement.replaceWith("\n");
    }
    for (const block of parsed.body.querySelectorAll("p, div, li, h1, h2, h3, h4, h5, h6, blockquote")) {
        block.append(document.createTextNode("\n"));
    }
    return (parsed.body.textContent || "")
        .replace(/[ \t]+\n/g, "\n")
        .replace(/\n{3,}/g, "\n\n")
        .trim();
}

export class ResourceNotesSpeaker extends Component {
    static template = "aps_sis.ResourceNotesSpeaker";
    static props = {
        record: { type: Object },
        readonly: { type: Boolean, optional: true },
    };

    setup() {
        this.notification = useService("notification");
    }

    get canSpeak() {
        return ["yes", "use_parent"].includes(this.props.record.data.has_notes);
    }

    speakNotes() {
        const text = htmlToText(this.props.record.data.notes);
        if (!text) {
            this.notification.add("There is no note text to speak.", { type: "warning" });
            return;
        }
        requestSpeech(this.env, text);
    }
}

registry.category("view_widgets").add("resource_notes_speaker", {
    component: ResourceNotesSpeaker,
});

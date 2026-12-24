'use strict';
// For the isolated test browser only. Never set a local description or return SDP.
async function probe() {
    const pc = new RTCPeerConnection({iceServers: []});
    try {
        pc.addTransceiver('video', {direction: 'recvonly'});
        const {sdp} = await pc.createOffer();
        return projectH264(RTCRtpReceiver.getCapabilities('video').codecs.filter(
            c => c.mimeType.toLowerCase() === 'video/h264').map(c => c.sdpFmtpLine || ''), sdp);
    } finally {
        pc.close();
    }

    function projectH264(caps, sdp) {
        function parameters(fmtp) {
            const values = new Map();
            for (const token of fmtp.split(';')) {
                const [k, v] = token.trim().toLowerCase().split('=');
                if (values.has(k)) return [];
                values.set(k, v);
            }
            const profile = values.get('profile-level-id');
            const mode = values.get('packetization-mode');
            const asymmetry = values.get('level-asymmetry-allowed');
            if (!/^[\da-f]{6}$/.test(profile) || mode !== '1') return [];
            return [{profile, asymmetry: asymmetry === '1'}];
        }
        const rtp = sdp.split(/\r?\n/);
        const profiles = new Set(rtp.map(l => /^a=rtpmap:(\d+) H264\/90000$/i.exec(l))
            .filter(Boolean).map(m => m[1]));
        const offered = rtp.flatMap(l => {
            const fmtp = /^a=fmtp:(\d+)\s+([^\r\n]+)$/i.exec(l);
            return fmtp && profiles.has(fmtp[1]) ? parameters(fmtp[2]) : [];
        });
        return {mode: 1, capable: caps.flatMap(parameters), offered};
    }
}
module.exports = {probe};

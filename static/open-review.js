const params = new URLSearchParams(location.search);
const videoId = params.get('video_id') || params.get('video');
location.replace(videoId && /^[\w-]+$/.test(videoId) ? '/#review/' + videoId : '/#library');
